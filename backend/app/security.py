import hashlib
import hmac
import secrets
import time
from collections import OrderedDict, deque
from threading import Lock

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings

SESSION_COOKIE = "analytics_session"
PASSWORD_ITERATIONS = 600_000


def normalize_workspace_id(value: str) -> str:
    canonical = value.lower()
    if not canonical or any(not (character.isalnum() or character in "_-") for character in canonical):
        raise HTTPException(400, "Workspace ID must contain only letters, numbers, underscores, or hyphens.")
    return canonical


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def _parse_password_hash(encoded: str) -> tuple[int, bytes, bytes]:
    algorithm, rounds, salt, digest = encoded.split("$")
    iterations = int(rounds)
    salt_bytes, digest_bytes = bytes.fromhex(salt), bytes.fromhex(digest)
    if algorithm != "pbkdf2_sha256" or not 200_000 <= iterations <= 2_000_000 or len(salt_bytes) < 16 or len(digest_bytes) != 32:
        raise ValueError("Invalid PBKDF2 password hash")
    return iterations, salt_bytes, digest_bytes


def verify_password(password: str, encoded: str | None) -> bool:
    if encoded is None:
        # Perform comparable work for an unknown user to reduce enumeration signals.
        hashlib.pbkdf2_hmac("sha256", password.encode(), b"\0" * 16, PASSWORD_ITERATIONS)
        return False
    iterations, salt, expected = _parse_password_hash(encoded)
    actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return hmac.compare_digest(actual, expected)


def validate_configuration() -> None:
    if not settings.demo_workspaces or any(normalize_workspace_id(ws) != ws for ws in settings.demo_workspaces):
        raise RuntimeError("DEMO_WORKSPACES must contain canonical workspace IDs.")
    if not settings.authentication_enabled:
        return
    if not settings.gateway_users or not settings.workspace_api_keys:
        raise RuntimeError("Authenticated mode requires GATEWAY_USERS and WORKSPACE_API_KEYS.")
    for workspace, key in settings.workspace_api_keys.items():
        if normalize_workspace_id(workspace) != workspace or not key.get_secret_value().strip():
            raise RuntimeError("Invalid workspace credential configuration.")
    for username, user in settings.gateway_users.items():
        if not username.strip() or not user.workspaces or any(ws not in settings.workspace_api_keys for ws in user.workspaces):
            raise RuntimeError("Each Gateway user requires at least one configured workspace.")
        _parse_password_hash(user.password_hash.get_secret_value())


class SessionStore:
    def __init__(self):
        self.sessions: dict[str, tuple[str, float]] = {}
        self.lock = Lock()

    @staticmethod
    def _key(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def create(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self.lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now}
            if len(self.sessions) >= 4096:
                raise HTTPException(503, "Session capacity reached. Please try again later.")
            self.sessions[self._key(token)] = (username, now + settings.session_ttl_seconds)
        return token

    def get(self, token: str | None) -> str | None:
        if not token:
            return None
        key = self._key(token)
        with self.lock:
            entry = self.sessions.get(key)
            if not entry:
                return None
            if entry[1] <= time.monotonic():
                self.sessions.pop(key, None)
                return None
            return entry[0]

    def revoke(self, token: str | None) -> None:
        if token:
            with self.lock:
                self.sessions.pop(self._key(token), None)


class RateLimiter:
    def __init__(self):
        self.requests: OrderedDict[str, deque[float]] = OrderedDict()
        self.lock = Lock()

    def allow(self, key: str, limit: int) -> bool:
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
            if len(timestamps) >= limit:
                return False
            timestamps.append(now)
            self.requests.move_to_end(key)
            return True


def session_info(request: Request) -> dict:
    enabled = settings.authentication_enabled
    username = request.app.state.sessions.get(request.cookies.get(SESSION_COOKIE)) if enabled else None
    user = settings.gateway_users.get(username) if username else None
    return {
        "auth_required": enabled,
        "authenticated": bool(user) if enabled else True,
        "username": username if user else None,
        "workspaces": user.workspaces if user else [] if enabled else settings.demo_workspaces,
        "max_upload_size_mb": settings.max_upload_size_mb,
    }


def authorize_workspace(request: Request, workspace_id: str) -> str:
    workspace = normalize_workspace_id(workspace_id)
    session = session_info(request)
    if not session["authenticated"]:
        raise HTTPException(401, "Please sign in to continue.")
    if workspace not in session["workspaces"]:
        raise HTTPException(403, "Access denied to the requested workspace.")
    if session["username"] and not request.app.state.user_limits.allow(session["username"], settings.gateway_user_requests_per_minute):
        raise HTTPException(429, "Request rate limit exceeded.", headers={"Retry-After": "60"})
    return workspace


class RequestLimitsMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app
        self.limiter = RateLimiter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == "/api/health":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        address = scope.get("client")
        if not self.limiter.allow(str(address[0]) if address else "unknown", settings.gateway_requests_per_minute):
            await JSONResponse({"detail": "Request rate limit exceeded."}, status_code=429, headers={"Retry-After": "60"})(scope, receive, send)
            return
        origin = headers.get(b"origin")
        if scope["method"] in {"POST", "PUT", "PATCH", "DELETE"} and origin:
            host = headers.get(b"host", b"").decode("latin1")
            allowed = set(settings.allowed_origins) | {f'{scope["scheme"]}://{host}'}
            if origin.decode("latin1") not in allowed:
                await JSONResponse({"detail": "Request origin is not permitted."}, status_code=403)(scope, receive, send)
                return
        upload = scope["path"] in {"/api/datasets/upload", "/api/kb/upload", "/api/sources/preview/file"}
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

        async def no_store_send(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), (b"cache-control", b"no-store")]}
            await send(message)

        await self.app(scope, limited_receive, no_store_send)
