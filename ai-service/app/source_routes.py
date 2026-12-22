from contextlib import contextmanager
import logging

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.models import CommitRequest, SheetsPreviewRequest, SourceScheduleRequest, ValidationRequest
from app.security import authorize_workspace
from app.services.connectors import sheets_account
from app.services.ingestion_service import IngestionError
from app.services import sync_service as sync

router = APIRouter(prefix="/sources")
logger = logging.getLogger(__name__)


def _call(func, *args):
    try:
        return func(*args)
    except sync.SourceError as exc:
        raise HTTPException(exc.status, {"message": str(exc), **exc.details}) from exc
    except IngestionError as exc:
        message = str(exc)
        if "row or column limit" in message:
            message = "تعداد سطرها یا ستون‌های فایل بیش از حد مجاز است. فایل را کوچک‌تر کنید."
        elif "empty" in message or "no usable" in message:
            message = "فایل خالی است. فایل دارای سطر و ستون انتخاب کنید."
        elif "maximum allowed size" in message:
            message = "حجم فایل بیش از حد مجاز است. فایل کوچک‌تری انتخاب کنید."
        elif "decode CSV" in message:
            message = "کدگذاری فایل CSV قابل تشخیص نیست. کدگذاری را انتخاب کنید."
        raise HTTPException(400, message) from exc
    except Exception as exc:
        logger.error("Source operation failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(500, "پردازش داده ناموفق بود. دوباره تلاش کنید.") from exc


@contextmanager
def _slot(request: Request):
    slots = request.app.state.ingestion_slots
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "در حال پردازش داده هستیم. کمی بعد دوباره تلاش کنید.")
    try:
        yield
    finally:
        slots.release()


@router.get("")
def sources(request: Request, workspace_id: str = Query(default="default")):
    return _call(sync.list_sources, authorize_workspace(request, workspace_id))


@router.get("/sheets/account")
def account(request: Request, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    return {"email": _call(sheets_account, ws).service_account_email}


@router.post("/preview/file")
async def file_preview(request: Request, file: UploadFile = File(...), workspace_id: str = Form(default="default"), sheet: str | None = Form(default=None), encoding: str | None = Form(default=None), source_id: int | None = Form(default=None)):
    original = (await request.form()).get("workspace_id", workspace_id)
    if not isinstance(original, str):
        raise HTTPException(400, "شناسه کسب‌وکار معتبر نیست.")
    ws = authorize_workspace(request, original)
    with _slot(request):
        payload = await file.read(settings.max_upload_size_mb * 1024 * 1024 + 1)
        return await run_in_threadpool(_call, sync.preview_file, ws, file.filename or "dataset.csv", payload, sheet, encoding, source_id)


@router.post("/preview/sheets")
def sheets_preview(request: Request, payload: SheetsPreviewRequest, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    with _slot(request):
        return _call(sync.preview_sheets, ws, payload.link, payload.sheet, payload.source_id)


@router.post("/validate")
def validate(request: Request, payload: ValidationRequest, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    with _slot(request):
        return _call(sync.validate_preview, ws, payload.session_id, payload.options.model_dump(), payload.keys)


@router.post("/commit")
def commit(request: Request, payload: CommitRequest, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    with _slot(request):
        return _call(sync.commit_preview, ws, payload.session_id, payload.model_dump())


@router.post("/suggest")
def suggest(request: Request, payload: ValidationRequest, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    with _slot(request):
        return _call(sync.suggest_mapping, ws, payload.session_id)


@router.get("/{source_id}/history")
def source_history(request: Request, source_id: int, workspace_id: str = Query(default="default")):
    return _call(sync.history, authorize_workspace(request, workspace_id), source_id)


@router.post("/{source_id}/sync")
def synchronize(request: Request, source_id: int, workspace_id: str = Query(default="default")):
    ws = authorize_workspace(request, workspace_id)
    with _slot(request):
        return _call(sync.synchronize, ws, source_id)


@router.post("/{source_id}/schedule")
def schedule(request: Request, source_id: int, payload: SourceScheduleRequest, workspace_id: str = Query(default="default")):
    return _call(sync.configure_source, authorize_workspace(request, workspace_id), source_id, payload.interval_minutes)


@router.post("/{source_id}/disconnect")
def disconnect(request: Request, source_id: int, workspace_id: str = Query(default="default")):
    return _call(sync.configure_source, authorize_workspace(request, workspace_id), source_id, None, True)
