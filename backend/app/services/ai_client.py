from typing import Any
import httpx
from fastapi import HTTPException

from app.config import settings


class AIServiceClient:
    def __init__(self, base_url: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or settings.ai_service_url).rstrip("/")
        self.timeout = timeout or settings.ai_request_timeout_seconds

    @staticmethod
    def _handle_response(response: httpx.Response) -> Any:
        if response.is_success:
            return response.json()

        detail: Any = response.text
        try:
            payload = response.json()
            detail = payload.get("detail", payload)
        except Exception:
            pass
        raise HTTPException(status_code=response.status_code, detail=detail)

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.get(url, params=params)
            return self._handle_response(resp)
        except HTTPException:
            raise
        except httpx.TimeoutException as exc:
            raise HTTPException(status_code=504, detail="AI Service timed out.") from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Could not reach AI Service at {self.base_url}: {exc}",
            ) from exc

    async def post_json(self, path: str, payload: dict[str, Any]) -> Any:
        url = f"{self.base_url}{path}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(url, json=payload)
            return self._handle_response(resp)
        except HTTPException:
            raise
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=504,
                detail="AI Service timed out while processing your analytical question.",
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Could not reach AI Service at {self.base_url}: {exc}",
            ) from exc

    async def upload_file(
        self,
        path: str,
        filename: str,
        content: bytes,
        content_type: str | None,
        workspace_id: str,
    ) -> Any:
        url = f"{self.base_url}{path}"
        files = {
            "file": (
                filename,
                content,
                content_type or "application/octet-stream",
            )
        }
        data = {"workspace_id": workspace_id}
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(url, files=files, data=data)
            return self._handle_response(resp)
        except HTTPException:
            raise
        except httpx.TimeoutException as exc:
            raise HTTPException(status_code=504, detail="File upload to AI Service timed out.") from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Could not reach AI Service at {self.base_url}: {exc}",
            ) from exc


ai_client = AIServiceClient()