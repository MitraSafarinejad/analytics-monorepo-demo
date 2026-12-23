from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, SecretStr
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.security import (
    SESSION_COOKIE, RateLimiter, RequestLimitsMiddleware, SessionStore,
    authorize_workspace, session_info, validate_configuration, verify_password,
)
from app.services.ai_client import ai_client


@asynccontextmanager
async def lifespan(application: FastAPI):
    validate_configuration()
    application.state.sessions = SessionStore()
    application.state.user_limits = RateLimiter()
    application.state.login_limits = RateLimiter()
    await ai_client.start()
    try:
        yield
    finally:
        await ai_client.close()


app = FastAPI(
    title="Glance API Gateway",
    version="1.0.0",
    description="Authenticated gateway connecting the frontend to the AI Analytics Service.",
    lifespan=lifespan,
)
app.add_middleware(RequestLimitsMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
    expose_headers=["Retry-After"],
)


class ChatQueryPayload(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str = Field(default="default")
    dashboard_context: dict[str, Any] | None = None


class LoginPayload(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=1024)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    try:
        ai_status = await ai_client.get("/health")
    except HTTPException:
        ai_status = {"status": "unreachable"}
    return {"status": "ok", "service": "backend-gateway", "ai_service": ai_status}


@app.get("/api/session")
def get_session(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return session_info(request)


@app.post("/api/auth/login")
async def login(payload: LoginPayload, request: Request, response: Response) -> dict[str, Any]:
    if not settings.authentication_enabled:
        return session_info(request)
    limiter = request.app.state.login_limits
    address = request.client.host if request.client else "unknown"
    if not limiter.allow(f"ip:{address}", settings.login_attempts_per_minute) or not limiter.allow(f"user:{payload.username}", settings.login_attempts_per_minute):
        raise HTTPException(429, "Too many sign-in attempts. Try again in a minute.", headers={"Retry-After": "60"})
    user = settings.gateway_users.get(payload.username)
    valid = await run_in_threadpool(verify_password, payload.password.get_secret_value(), user.password_hash.get_secret_value() if user else None)
    if not valid or user is None:
        raise HTTPException(401, "Invalid username or password.")
    sessions = request.app.state.sessions
    sessions.revoke(request.cookies.get(SESSION_COOKIE))
    token = sessions.create(payload.username)
    response.set_cookie(SESSION_COOKIE, token, max_age=settings.session_ttl_seconds, httponly=True,
                        secure=settings.session_cookie_secure, samesite="strict", path="/api")
    response.headers["Cache-Control"] = "no-store"
    return {"auth_required": True, "authenticated": True, "username": payload.username,
            "workspaces": user.workspaces, "max_upload_size_mb": settings.max_upload_size_mb}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    request.app.state.sessions.revoke(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/api", httponly=True, secure=settings.session_cookie_secure, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"signed_out": True}


async def upload_workspace_id(request: Request, workspace_id: str = Form(default="default")) -> str:
    original = (await request.form()).get("workspace_id", workspace_id)
    if not isinstance(original, str):
        raise HTTPException(400, "Workspace ID must be a string.")
    return authorize_workspace(request, original)


async def forward_upload(file: UploadFile, workspace_id: str, path: str, default_filename: str, fields: dict[str, str] | None = None) -> Any:
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if file.size is None:
        def size_of_file() -> int:
            file.file.seek(0, 2)
            return file.file.tell()
        file_size = await run_in_threadpool(size_of_file)
    else:
        file_size = file.size
    if file_size > max_bytes:
        raise HTTPException(413, "Upload exceeds the permitted file size.")
    if not file_size:
        raise HTTPException(400, "Uploaded file is empty.")
    await file.seek(0)
    arguments = dict(path=path, filename=file.filename or default_filename, content=file.file, content_type=file.content_type, workspace_id=workspace_id)
    if fields is not None:
        arguments["fields"] = fields
    return await ai_client.upload_file(**arguments)


@app.post("/api/datasets/upload")
async def upload_dataset(file: UploadFile = File(...), workspace_id: str = Depends(upload_workspace_id)) -> Any:
    return await forward_upload(file, workspace_id, "/datasets/upload", "dataset.csv")


@app.get("/api/datasets")
async def list_datasets(request: Request, workspace_id: str = Query(default="default")) -> Any:
    workspace = authorize_workspace(request, workspace_id)
    return await ai_client.get("/datasets", params={"workspace_id": workspace}, workspace_id=workspace)


@app.post("/api/kb/upload")
async def upload_kb_document(file: UploadFile = File(...), workspace_id: str = Depends(upload_workspace_id)) -> Any:
    return await forward_upload(file, workspace_id, "/kb/upload", "document.txt")


@app.get("/api/kb/documents")
async def list_kb_documents(request: Request, workspace_id: str = Query(default="default")) -> Any:
    workspace = authorize_workspace(request, workspace_id)
    return await ai_client.get("/kb/documents", params={"workspace_id": workspace}, workspace_id=workspace)


@app.get("/api/schema")
async def get_schema(request: Request, workspace_id: str = Query(default="default"), include_sample_rows: bool = Query(default=False)) -> Any:
    workspace = authorize_workspace(request, workspace_id)
    return await ai_client.get("/schema", params={"workspace_id": workspace, "include_sample_rows": include_sample_rows}, workspace_id=workspace)


@app.post("/api/chat")
async def ask_question(request: Request, payload: ChatQueryPayload) -> Any:
    workspace = authorize_workspace(request, payload.workspace_id)
    body = {"question": payload.question, "workspace_id": workspace}
    if payload.dashboard_context is not None:
        body["dashboard_context"] = payload.dashboard_context
    return await ai_client.post_json("/chat", payload=body, workspace_id=workspace)


@app.get("/api/sources")
async def sources(request: Request, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    return await ai_client.get("/sources", {"workspace_id": ws}, ws)


@app.get("/api/sources/sheets/account")
async def sheets_account(request: Request, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    return await ai_client.get("/sources/sheets/account", {"workspace_id": ws}, ws)


@app.post("/api/sources/preview/file")
async def preview_source(file: UploadFile = File(...), workspace_id: str = Depends(upload_workspace_id), sheet: str | None = Form(default=None), encoding: str | None = Form(default=None), source_id: int | None = Form(default=None)):
    fields = {key: str(value) for key, value in {"sheet": sheet, "encoding": encoding, "source_id": source_id}.items() if value is not None}
    return await forward_upload(file, workspace_id, "/sources/preview/file", "dataset.csv", fields)


@app.post("/api/sources/{action:path}")
async def source_action(request: Request, action: str, payload: dict[str, Any], workspace_id: str = Query(default="default")):
    from re import fullmatch
    if action not in {"preview/sheets", "validate", "commit", "suggest"} and not fullmatch(r"[1-9][0-9]*/(?:sync|schedule|disconnect)", action):
        raise HTTPException(404, "مسیر پیدا نشد.")
    ws = authorize_workspace(request, workspace_id)
    return await ai_client.post_json(f"/sources/{action}", payload, ws, {"workspace_id": ws})


@app.get("/api/sources/{source_id}/history")
async def source_history(request: Request, source_id: int, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    return await ai_client.get(f"/sources/{source_id}/history", {"workspace_id": ws}, ws)


@app.get("/api/metrics/{view}")
async def metrics(request: Request, view: str, workspace_id: str = Query(default="default")):
    if view not in {"dashboard", "available", "summary", "series", "breakdowns", "status", "config"}:
        raise HTTPException(404, "مسیر پیدا نشد.")
    ws = authorize_workspace(request, workspace_id)
    params = {key: request.query_params[key] for key in ("start", "end", "calendar", "dimension", "value", "preset", "rank_metric") if key in request.query_params}
    return await ai_client.get(f"/metrics/{view}", {**params, "workspace_id": ws}, ws)


@app.post("/api/metrics/config")
async def dashboard_config(request: Request, payload: dict[str, Any], workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    return await ai_client.post_json("/metrics/config", payload, ws, {"workspace_id": ws})


@app.post("/api/metrics/rank-search")
async def dashboard_rank_search(request: Request, payload: dict[str, Any], workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    return await ai_client.post_json("/metrics/rank-search", payload, ws, {"workspace_id": ws})
