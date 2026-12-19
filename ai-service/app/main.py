from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.agent.orchestrator import AnalyticsReActAgent
from app.config import settings
from app.database import WorkspaceIDError, init_db, normalize_workspace_id
from app.models import ChatRequest, ChatResponse, DatasetInfo, KBDocumentInfo
from app.services.ingestion_service import (
    IngestionError,
    ingest_dataset,
    ingest_knowledge_document,
    list_datasets,
    list_kb_documents,
)
from app.tools.schema_tool import get_database_schema


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Analytics AI Service",
    version="1.0.0",
    description="Owns data ingestion, local storage, FTS5 RAG, SQLGlot safety, smart charts, and ReAct agent.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(WorkspaceIDError)
async def invalid_workspace(_request: Request, exc: WorkspaceIDError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


async def upload_workspace_id(request: Request, workspace_id: str = Form(default="default")) -> str:
    # FastAPI replaces an explicitly blank form field with its default. Check the
    # original field so an invalid workspace cannot silently become "default".
    original = (await request.form()).get("workspace_id", workspace_id)
    if not isinstance(original, str):
        raise WorkspaceIDError("Workspace ID must be a string.")
    return normalize_workspace_id(original)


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
    file: UploadFile = File(...),
    workspace_id: str = Depends(upload_workspace_id),
):
    content = await file.read()
    filename = file.filename or "dataset.csv"
    try:
        return ingest_dataset(filename=filename, content=content, workspace_id=workspace_id)
    except (IngestionError, WorkspaceIDError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Unexpected ingestion error: {exc}") from exc


@app.get("/datasets", response_model=list[DatasetInfo])
def get_datasets(workspace_id: str = Query(default="default")):
    return list_datasets(workspace_id=workspace_id)


@app.post("/kb/upload", response_model=KBDocumentInfo)
async def upload_kb_document(
    file: UploadFile = File(...),
    workspace_id: str = Depends(upload_workspace_id),
):
    content = await file.read()
    filename = file.filename or "document.txt"
    try:
        return ingest_knowledge_document(filename=filename, content=content, workspace_id=workspace_id)
    except (IngestionError, WorkspaceIDError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Unexpected KB ingestion error: {exc}") from exc


@app.get("/kb/documents", response_model=list[KBDocumentInfo])
def get_kb_documents(workspace_id: str = Query(default="default")):
    return list_kb_documents(workspace_id=workspace_id)


@app.get("/schema")
def get_schema(
    workspace_id: str = Query(default="default"),
    include_sample_rows: bool = Query(default=False),
) -> dict[str, Any]:
    return get_database_schema(
        workspace_id=workspace_id,
        include_sample_rows=include_sample_rows,
    )


@app.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest) -> ChatResponse:
    agent = AnalyticsReActAgent()
    return agent.run(question=request.question, workspace_id=request.workspace_id)
