from pathlib import Path
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

AI_SERVICE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AI_SERVICE_ROOT.parent


class Settings(BaseSettings):
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    database_path: str = "data/app.db"
    upload_dir: str = "data/uploads"
    max_upload_size_mb: int = Field(default=20, gt=0)
    max_dataset_rows: int = Field(default=250_000, gt=0)
    max_dataset_columns: int = Field(default=500, gt=0, le=2000)
    max_dataset_cells: int = Field(default=2_000_000, gt=0)
    max_document_chars: int = Field(default=2_000_000, gt=0)
    sql_row_limit: int = Field(default=100, gt=0)
    sql_query_timeout_seconds: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    sql_max_value_bytes: int = Field(default=1_000_000, gt=0)
    default_workspace: str = "default"
    max_agent_iterations: int = Field(default=6, gt=0)
    max_agent_tool_calls: int = Field(default=12, gt=0)
    agent_timeout_seconds: float = Field(default=90.0, gt=0, allow_inf_nan=False)
    gemini_request_timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    gemini_max_output_tokens: int = Field(default=8192, gt=0)
    max_tool_context_chars: int = Field(default=50_000, gt=0)
    auth_required: bool = False
    workspace_api_keys: dict[str, SecretStr] = Field(default_factory=dict)
    requests_per_minute: int = Field(default=60, gt=0)
    max_concurrent_chats: int = Field(default=4, gt=0)
    max_concurrent_ingestions: int = Field(default=2, gt=0)
    sheets_credentials_files: dict[str, str] = Field(default_factory=dict)
    sync_poll_seconds: int = Field(default=30, ge=1)
    import_session_minutes: int = Field(default=60, ge=5)
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    model_config = SettingsConfigDict(
        env_file=(str(AI_SERVICE_ROOT / ".env"), str(REPO_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def resolved_db_path(self) -> Path:
        path = Path(self.database_path)
        if not path.is_absolute():
            path = AI_SERVICE_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resolved_upload_dir(self) -> Path:
        path = Path(self.upload_dir)
        if not path.is_absolute():
            path = AI_SERVICE_ROOT / path
        path.mkdir(parents=True, exist_ok=True)
        return path


settings = Settings()
