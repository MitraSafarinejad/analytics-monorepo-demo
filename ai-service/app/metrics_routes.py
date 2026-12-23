"""Authenticated dashboard API. No arbitrary SQL or user-provided expressions."""
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from app.database import get_connection
from app.models import DashboardSettings, RankSearchRequest
from app.security import authorize_workspace
from app.services.metrics_engine import dashboard, source_status
from app.services.semantic_layer import MetricsError, save_settings

router = APIRouter(prefix="/metrics")
logger = logging.getLogger(__name__)


@router.get("/status")
def status(request: Request, workspace_id: str = Query(default="default")):
    workspace = authorize_workspace(request, workspace_id)
    conn = get_connection(True)
    try:
        return source_status(conn, workspace)
    finally:
        conn.close()


@router.post("/config")
def configure(request: Request, payload: DashboardSettings, workspace_id: str = Query(default="default")):
    workspace = authorize_workspace(request, workspace_id)
    try:
        return save_settings(workspace, payload)
    except MetricsError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/{view}")
def metrics(request: Request, view: Literal["dashboard", "available", "summary", "series", "breakdowns", "config"],
            workspace_id: str = Query(default="default"), start: str | None = Query(default=None, max_length=20), end: str | None = Query(default=None, max_length=20),
            calendar: Literal["jalali", "gregorian"] = "gregorian", dimension: str | None = Query(default=None, max_length=20), value: str | None = Query(default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$"), preset: Literal["7", "30", "90", "month", "all"] | None = None,
            rank_metric: str | None = Query(default=None, max_length=32)):
    workspace = authorize_workspace(request, workspace_id)
    slots = request.app.state.metrics_slots
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "داشبورد در حال پردازش است. کمی بعد تلاش کنید.")
    try:
        response = dashboard(workspace, start, end, calendar, dimension, value, include_details=view in ("dashboard", "series", "breakdowns"), preset=preset, rank_metric=rank_metric)
        if view == "dashboard":
            return response
        keys = {"available": ("metrics", "pages", "warnings"), "summary": ("metrics", "period", "warnings"), "series": ("series", "period"),
                "breakdowns": ("breakdowns", "period", "filter"), "config": ("config", "datasets", "dataset", "relationships", "pages", "warnings")}[view]
        return {key: response[key] for key in keys}
    except MetricsError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        logger.error("Dashboard calculation failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(500, "محاسبه داشبورد ناموفق بود. دوباره تلاش کنید.") from exc
    finally:
        slots.release()


@router.post("/rank-search")
def rank_search(request: Request, payload: RankSearchRequest, workspace_id: str = Query(default="default")):
    workspace = authorize_workspace(request, workspace_id)
    slots = request.app.state.metrics_slots
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "داشبورد در حال پردازش است. کمی بعد تلاش کنید.")
    try:
        report = dashboard(workspace, payload.start, payload.end, payload.calendar, payload.dimension, payload.value,
                           preset=payload.preset, rank_metric=payload.rank_metric, rank_search=payload.search, rank_dimension=payload.rank_dimension)
        return {"breakdowns": report["breakdowns"]}
    except MetricsError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        slots.release()
