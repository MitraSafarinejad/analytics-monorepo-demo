import logging
from typing import Any, BinaryIO

import httpx
from fastapi import HTTPException

from app.config import settings

logger = logging.getLogger(__name__)


def _browser_safe_numbers(value: Any) -> Any:
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > 2**53 - 1:
        return str(value)
    if isinstance(value, dict):
        return {key: _browser_safe_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_browser_safe_numbers(item) for item in value]
    return value


class AIServiceClient:
    def __init__(self, base_url: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or settings.ai_service_url).rstrip("/")
        self.timeout = timeout or settings.ai_request_timeout_seconds
        self._client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(self.timeout, connect=5.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @staticmethod
    def _handle_response(response: httpx.Response) -> Any:
        if response.is_success:
            try:
                return _browser_safe_numbers(response.json())
            except ValueError as exc:
                raise HTTPException(502, "AI Service returned an invalid response.") from exc
        response_headers = {key: response.headers[key] for key in ("Retry-After", "WWW-Authenticate") if key in response.headers}
        try:
            payload = response.json()
            detail = payload.get("detail", "AI Service request failed.") if isinstance(payload, dict) else "AI Service request failed."
        except ValueError:
            detail = "AI Service request failed."
        raise HTTPException(status_code=response.status_code, detail=detail, headers=response_headers)

    async def _request(self, method: str, path: str, workspace_id: str | None = None, **kwargs: Any) -> Any:
        if self._client is None:
            raise HTTPException(503, "AI Service client is not available.")
        headers: dict[str, str] = {}
        if workspace_id is not None and settings.authentication_enabled:
            key = settings.workspace_api_keys.get(workspace_id)
            if key is None:
                raise HTTPException(403, "No service credential is configured for this workspace.")
            headers["Authorization"] = f"Bearer {key.get_secret_value()}"
        try:
            response = await self._client.request(method, path, headers=headers, **kwargs)
            return self._handle_response(response)
        except httpx.TimeoutException as exc:
            logger.warning("AI Service timed out", extra={"path": path})
            raise HTTPException(504, "AI Service timed out.") from exc
        except httpx.RequestError as exc:
            logger.warning("AI Service unreachable", extra={"path": path, "error_type": type(exc).__name__})
            raise HTTPException(502, "Could not reach AI Service.") from exc

    async def get(self, path: str, params: dict[str, Any] | None = None, workspace_id: str | None = None) -> Any:
        return await self._request("GET", path, workspace_id, params=params)

    async def post_json(self, path: str, payload: dict[str, Any], workspace_id: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request("POST", path, workspace_id, json=payload, params=params)

    async def upload_file(
        self, path: str, filename: str, content: BinaryIO, content_type: str | None, workspace_id: str, fields: dict[str, str] | None = None
    ) -> Any:
        files = {"file": (filename, content, content_type or "application/octet-stream")}
        return await self._request("POST", path, workspace_id, files=files, data={**(fields or {}), "workspace_id": workspace_id})


ai_client = AIServiceClient()
