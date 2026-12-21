from pathlib import Path
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_ROOT.parent


class GatewayUser(BaseModel):
    password_hash: SecretStr
    workspaces: list[str]


class BackendSettings(BaseSettings):
    ai_service_url: str = "http://127.0.0.1:8001"
    ai_request_timeout_seconds: float = Field(default=240.0, gt=0)
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    auth_required: bool = False
    workspace_api_keys: dict[str, SecretStr] = Field(default_factory=dict)
    gateway_users: dict[str, GatewayUser] = Field(default_factory=dict)
    demo_workspaces: list[str] = Field(default_factory=lambda: ["default"])
    session_ttl_seconds: int = Field(default=28800, gt=0)
    session_cookie_secure: bool = False
    max_upload_size_mb: int = Field(default=20, gt=0)
    gateway_requests_per_minute: int = Field(default=120, gt=0)
    gateway_user_requests_per_minute: int = Field(default=60, gt=0)
    login_attempts_per_minute: int = Field(default=5, gt=0)

    model_config = SettingsConfigDict(
        env_file=(str(BACKEND_ROOT / ".env"), str(REPO_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def allowed_origins(self) -> list[str]:
        origins = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        return origins

    @property
    def authentication_enabled(self) -> bool:
        return bool(self.auth_required or self.workspace_api_keys or self.gateway_users)


settings = BackendSettings()
