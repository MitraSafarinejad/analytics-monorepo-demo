from typing import Any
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


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str = Field(default="default")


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
