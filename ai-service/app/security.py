import hmac
import time
from collections import OrderedDict, deque
from threading import Lock

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings
from app.database import normalize_workspace_id


def validate_auth_configuration() -> None:
    keys = settings.workspace_api_keys
    if settings.auth_required and not keys:
        raise RuntimeError("AUTH_REQUIRED requires WORKSPACE_API_KEYS.")
    for workspace, key in keys.items():
        if normalize_workspace_id(workspace) != workspace or not key.get_secret_value().strip():
            raise RuntimeError("Workspace API keys require canonical workspace IDs and non-empty secrets.")


def authorize_workspace(request: Request, workspace_id: str) -> str:
    workspace = normalize_workspace_id(workspace_id)
    keys = settings.workspace_api_keys
    if not settings.auth_required and not keys:
        return workspace
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Bearer authentication required.", headers={"WWW-Authenticate": "Bearer"})
    matched = {
        ws for ws, secret in keys.items()
        if hmac.compare_digest(token.encode(), secret.get_secret_value().encode())
    }
    if not matched:
        raise HTTPException(401, "Invalid bearer token.", headers={"WWW-Authenticate": "Bearer"})
    if workspace not in matched:
        raise HTTPException(403, "Access denied to the requested workspace.")
    return workspace


class RequestLimitsMiddleware:
    """Process-local request rate and streaming body bounds."""

    def __init__(self, app: ASGIApp):
        self.app = app
        self.requests: OrderedDict[str, deque[float]] = OrderedDict()
        self.lock = Lock()

    def _allow(self, key: str) -> bool:
        now = time.monotonic()
        with self.lock:
            while self.requests and next(iter(self.requests.values()))[-1] <= now - 60:
                self.requests.popitem(last=False)
            if key not in self.requests:
                if len(self.requests) >= 4096:
                    return False
                self.requests[key] = deque()
            timestamps = self.requests[key]
            while timestamps and timestamps[0] <= now - 60:
                timestamps.popleft()
            if len(timestamps) >= settings.requests_per_minute:
                return False
            timestamps.append(now)
            self.requests.move_to_end(key)
            return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == "/health":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        client = scope.get("client")
        # Do not key on unverified client-supplied headers or bearer tokens.
        key = str(client[0]) if client else "unknown"
        if not self._allow(key):
            await JSONResponse({"detail": "Request rate limit exceeded."}, status_code=429, headers={"Retry-After": "60"})(scope, receive, send)
            return
        upload = scope["path"] in ("/datasets/upload", "/kb/upload", "/sources/preview/file")
        limit = settings.max_upload_size_mb * 1024 * 1024 + 65536 if upload else 65536
        length = headers.get(b"content-length", b"0")
        if length.isdigit() and int(length) > limit:
            await JSONResponse({"detail": "Request body exceeds the permitted size."}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, "Request body exceeds the permitted size.")
            return message

        await self.app(scope, limited_receive, send)
