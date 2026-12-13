from typing import Any
from fastapi import FastAPI, File, Form, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.config import settings
from app.services.ai_client import ai_client

app = FastAPI(
    title="Analytics Backend API Gateway",
    version="1.0.0",
    description="Application API Gateway connecting the Frontend to the AI Analytics Service.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins + ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatQueryPayload(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str = Field(default="default")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    ai_status: dict[str, Any]
    try:
        ai_status = await ai_client.get("/health")
    except Exception as exc:
        ai_status = {"status": "unreachable", "detail": str(exc)}

    return {
        "status": "ok",
        "service": "backend-gateway",
        "ai_service": ai_status,
    }


@app.post("/api/datasets/upload")
async def upload_dataset(
    file: UploadFile = File(...),
    workspace_id: str = Form(default="default"),
) -> Any:
    content = await file.read()
    return await ai_client.upload_file(
        path="/datasets/upload",
        filename=file.filename or "dataset.csv",
        content=content,
        content_type=file.content_type,
        workspace_id=workspace_id,
    )


@app.get("/api/datasets")
async def list_datasets(workspace_id: str = Query(default="default")) -> Any:
    return await ai_client.get("/datasets", params={"workspace_id": workspace_id})


@app.post("/api/kb/upload")
async def upload_kb_document(
    file: UploadFile = File(...),
    workspace_id: str = Form(default="default"),
) -> Any:
    content = await file.read()
    return await ai_client.upload_file(
        path="/kb/upload",
        filename=file.filename or "document.txt",
        content=content,
        content_type=file.content_type,
        workspace_id=workspace_id,
    )


@app.get("/api/kb/documents")
async def list_kb_documents(workspace_id: str = Query(default="default")) -> Any:
    return await ai_client.get("/kb/documents", params={"workspace_id": workspace_id})


@app.get("/api/schema")
async def get_schema(
    workspace_id: str = Query(default="default"),
    include_sample_rows: bool = Query(default=False),
) -> Any:
    return await ai_client.get(
        "/schema",
        params={"workspace_id": workspace_id, "include_sample_rows": include_sample_rows},
    )


@app.post("/api/chat")
async def ask_question(payload: ChatQueryPayload) -> Any:
    return await ai_client.post_json("/chat", payload=payload.model_dump())