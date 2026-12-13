from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

AI_SERVICE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AI_SERVICE_ROOT.parent


class Settings(BaseSettings):
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    database_path: str = "data/app.db"
    upload_dir: str = "data/uploads"
    max_upload_size_mb: int = 20
    sql_row_limit: int = 100
    default_workspace: str = "default"
    max_agent_iterations: int = 6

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