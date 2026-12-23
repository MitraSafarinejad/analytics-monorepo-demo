from contextlib import asynccontextmanager
from typing import Any
import logging
from threading import BoundedSemaphore

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.agent.orchestrator import AnalyticsReActAgent
from app.config import settings
from app.database import WorkspaceIDError, init_db
from app.models import ChatRequest, ChatResponse, DatasetInfo, KBDocumentInfo
from app.services.ingestion_service import (
    IngestionError,
    ingest_dataset,
    ingest_knowledge_document,
    list_datasets,
    list_kb_documents,
)
from app.tools.schema_tool import get_database_schema
from app.security import RequestLimitsMiddleware, authorize_workspace, validate_auth_configuration
from app.source_routes import router as source_router
from app.metrics_routes import router as metrics_router
from app.services.sync_service import run_due_sources
from app.services.connectors import validate_sheets_configuration
from threading import Event, Thread

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_auth_configuration()
    validate_sheets_configuration()
    init_db()
    _app.state.chat_slots = BoundedSemaphore(settings.max_concurrent_chats)
    _app.state.ingestion_slots = BoundedSemaphore(settings.max_concurrent_ingestions)
    _app.state.metrics_slots = BoundedSemaphore(2)
    stop = Event()
    def scheduler():
        while not stop.wait(settings.sync_poll_seconds):
            if _app.state.ingestion_slots.acquire(blocking=False):
                try:
                    run_due_sources()
                except Exception as exc:
                    logger.error("Scheduled synchronization failed", extra={"error_type": type(exc).__name__})
                finally:
                    _app.state.ingestion_slots.release()
    worker = Thread(target=scheduler, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=2)


app = FastAPI(
    title="Glance AI Service",
    version="1.0.0",
    description="Owns data ingestion, local storage, FTS5 RAG, SQLGlot safety, smart charts, and ReAct agent.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestLimitsMiddleware)
app.include_router(source_router)
app.include_router(metrics_router)


@app.exception_handler(WorkspaceIDError)
async def invalid_workspace(_request: Request, exc: WorkspaceIDError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


async def upload_workspace_id(request: Request, workspace_id: str = Form(default="default")) -> str:
    # FastAPI replaces an explicitly blank form field with its default. Check the
    # original field so an invalid workspace cannot silently become "default".
    original = (await request.form()).get("workspace_id", workspace_id)
    if not isinstance(original, str):
        raise WorkspaceIDError("Workspace ID must be a string.")
    return authorize_workspace(request, original)


async def _read_upload(file: UploadFile) -> bytes:
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(413, "Upload exceeds the permitted file size.")
    return content


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "ai-service",
        "model": settings.gemini_model,
        "gemini_configured": bool(
            settings.gemini_api_key and settings.gemini_api_key != "your_gemini_api_key_here"
        ),
    }


@app.post("/datasets/upload", response_model=DatasetInfo)
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
    workspace_id: str = Depends(upload_workspace_id),
):
    slots = request.app.state.ingestion_slots
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "Too many concurrent uploads.", headers={"Retry-After": "1"})
    try:
        content = await _read_upload(file)
        return await run_in_threadpool(ingest_dataset, filename=file.filename or "dataset.csv", content=content, workspace_id=workspace_id)
    except HTTPException:
        raise
    except (IngestionError, WorkspaceIDError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Dataset ingestion failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=500, detail="Dataset ingestion failed.") from exc
    finally:
        slots.release()


@app.get("/datasets", response_model=list[DatasetInfo])
def get_datasets(request: Request, workspace_id: str = Query(default="default")):
    return list_datasets(workspace_id=authorize_workspace(request, workspace_id))


@app.post("/kb/upload", response_model=KBDocumentInfo)
async def upload_kb_document(
    request: Request,
    file: UploadFile = File(...),
    workspace_id: str = Depends(upload_workspace_id),
):
    slots = request.app.state.ingestion_slots
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "Too many concurrent uploads.", headers={"Retry-After": "1"})
    try:
        content = await _read_upload(file)
        return await run_in_threadpool(ingest_knowledge_document, filename=file.filename or "document.txt", content=content, workspace_id=workspace_id)
    except HTTPException:
        raise
    except (IngestionError, WorkspaceIDError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Knowledge ingestion failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(status_code=500, detail="Knowledge ingestion failed.") from exc
    finally:
        slots.release()


@app.get("/kb/documents", response_model=list[KBDocumentInfo])
def get_kb_documents(request: Request, workspace_id: str = Query(default="default")):
    return list_kb_documents(workspace_id=authorize_workspace(request, workspace_id))


@app.get("/schema")
def get_schema(
    request: Request,
    workspace_id: str = Query(default="default"),
    include_sample_rows: bool = Query(default=False),
) -> dict[str, Any]:
    return get_database_schema(
        workspace_id=authorize_workspace(request, workspace_id),
        include_sample_rows=include_sample_rows,
    )


@app.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest, http_request: Request) -> ChatResponse:
    workspace = authorize_workspace(http_request, request.workspace_id)
    slots = http_request.app.state.chat_slots
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "Too many concurrent analytical requests.", headers={"Retry-After": "1"})
    try:
        agent = AnalyticsReActAgent()
        try:
            arguments = {"question": request.question, "workspace_id": workspace}
            if request.dashboard_context is not None:
                arguments["dashboard_context"] = request.dashboard_context
            return agent.run(**arguments)
        finally:
            agent.gemini.close()
    finally:
        slots.release()
