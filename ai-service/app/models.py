from typing import Any, Literal
from pydantic import BaseModel, Field


class ColumnProfile(BaseModel):
    name: str
    original_name: str | None = None
    warnings: list[str] = Field(default_factory=list)
    sqlite_type: str
    semantic_type: str
    null_count: int = 0
    distinct_count: int = 0
    sample_values: list[str] = Field(default_factory=list)
    min: Any | None = None
    max: Any | None = None
    role: str | None = None
    currency_unit: str | None = None


class MappingOptions(BaseModel):
    roles: dict[str, str] = Field(default_factory=dict, max_length=500)
    required: list[str] = Field(default_factory=list, max_length=500)
    currency: Literal["rial", "toman", "unspecified"] | None = None
    calendar: Literal["auto", "jalali", "gregorian"] = "auto"
    date_order: Literal["auto", "dmy", "mdy"] = "auto"


class ValidationRequest(BaseModel):
    session_id: str = Field(min_length=32, max_length=32)
    options: MappingOptions
    keys: list[str] = Field(default_factory=list, max_length=10)


class CommitRequest(ValidationRequest):
    name: str = Field(min_length=1, max_length=120)
    strategy: Literal["snapshot", "incremental"] = "snapshot"
    confirm_snapshot: bool = False
    confirm_replace: bool = False
    allow_rejected: bool = False
    interval_minutes: int = Field(default=0, ge=0, le=43200)


class SheetsPreviewRequest(BaseModel):
    link: str = Field(min_length=1, max_length=600)
    sheet: str | None = Field(default=None, max_length=200)
    source_id: int | None = Field(default=None, gt=0)


class SourceScheduleRequest(BaseModel):
    interval_minutes: int = Field(ge=0, le=43200)


class DashboardSettings(BaseModel):
    dataset_id: int | None = Field(default=None, gt=0)
    amount_grain: Literal["auto", "invoice", "line"] = "auto"
    net_mode: Literal["auto", "none", "already_net", "completed", "separate"] = "auto"
    net_amount_column: str | None = Field(default=None, max_length=60)
    completed_status: str = Field(default="completed", min_length=1, max_length=100)
    cost_mode: Literal["auto", "recorded", "cogs_total", "cogs_unit", "all_expenses"] = "auto"
    operating_expense_column: str | None = Field(default=None, max_length=60)
    all_expenses_confirmed: bool = False
    legacy_currency: Literal["unspecified", "rial", "toman"] = "unspecified"
    display_currency: Literal["rial", "toman"] = "toman"
    poll_seconds: int = Field(default=30, ge=15, le=300)
    product_dataset_id: int | None = Field(default=None, gt=0)
    customer_dataset_id: int | None = Field(default=None, gt=0)


class DatasetInfo(BaseModel):
    id: int
    workspace_id: str
    dataset_name: str
    table_name: str
    original_filename: str
    row_count: int
    columns: list[ColumnProfile]
    status: str
    created_at: str


class KBDocumentInfo(BaseModel):
    id: int
    workspace_id: str
    filename: str
    file_type: str
    chunk_count: int
    char_count: int
    status: str
    created_at: str


class DashboardContext(BaseModel):
    start: str | None = Field(default=None, max_length=20)
    end: str | None = Field(default=None, max_length=20)
    calendar: Literal["jalali", "gregorian"] = "gregorian"
    preset: Literal["7", "30", "90", "month", "all"] | None = None
    dimension: Literal["product", "category", "branch", "customer"] | None = None
    value: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    metric_id: str | None = Field(default=None, max_length=32)


class RankSearchRequest(DashboardContext):
    rank_metric: str | None = Field(default=None, max_length=32)
    rank_dimension: Literal["product", "category", "branch", "customer"]
    search: str = Field(min_length=1, max_length=100)


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str = Field(default="default")
    dashboard_context: DashboardContext | None = None


class TraceStep(BaseModel):
    step: int
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: str  # "success" | "error"
    observation_summary: str
    duration_ms: float


class TokenUsage(BaseModel):
    prompt_tokens: int | None = None
    candidates_tokens: int | None = None
    total_tokens: int | None = None


class QueryTable(BaseModel):
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool = False
    result_limited: bool = False


class ChatResponse(BaseModel):
    answer: str
    sql: str | None = None
    table: QueryTable | None = None
    chart: dict[str, Any] | None = None
    trace: list[TraceStep] = Field(default_factory=list)
    token_usage: TokenUsage | None = None
    latency_ms: float
    verification: dict[str, Any] | None = None
