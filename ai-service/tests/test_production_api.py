import pytest
from fastapi.testclient import TestClient
from fastapi import FastAPI, Request
from pydantic import SecretStr
from types import SimpleNamespace

from app.config import settings
from app.main import app
from app.security import RequestLimitsMiddleware
from app.models import ChatResponse


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "api.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "requests_per_minute", 10000)
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "workspace_api_keys", {"sales": SecretStr("test-sales"), "hr": SecretStr("test-hr")})
    with TestClient(app) as client:
        yield client


def test_workspace_authorization_for_all_business_routes(api):
    headers = {"Authorization": "Bearer test-sales"}
    assert api.get("/health").status_code == 200
    assert api.get("/datasets?workspace_id=sales").status_code == 401
    assert api.get("/datasets?workspace_id=sales", headers={"Authorization": "Bearer wrong"}).status_code == 401
    for route in ("/datasets", "/schema", "/kb/documents"):
        assert api.get(route, params={"workspace_id": "hr"}, headers=headers).status_code == 403
    assert api.post("/chat", headers=headers, json={"question": "Revenue?", "workspace_id": "hr"}).status_code == 403
    for route, filename in (("/datasets/upload", "data.csv"), ("/kb/upload", "rules.txt")):
        assert api.post(route, headers=headers, data={"workspace_id": "hr"}, files={"file": (filename, b"value\n1\n")}).status_code == 403
    response = api.post("/datasets/upload", headers=headers, data={"workspace_id": "sales"}, files={"file": ("sales.csv", b"value\n1\n")})
    assert response.status_code == 200
    assert api.get("/datasets?workspace_id=sales", headers=headers).json()[0]["row_count"] == 1


def test_upload_limit_and_rate_limit(api, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_size_mb", 1)
    response = api.post("/datasets/upload", headers={"Authorization": "Bearer test-sales"}, data={"workspace_id": "sales"},
                        files={"file": ("large.csv", b"x" * (1024 * 1024 + 1))})
    assert response.status_code == 413
    monkeypatch.setattr(settings, "requests_per_minute", 2)
    middleware = RequestLimitsMiddleware(app)
    assert middleware._allow("test")
    assert middleware._allow("test")
    assert not middleware._allow("test")


def test_authorized_chat_and_concurrency_gate(api, monkeypatch):
    import app.main as main

    calls = []
    closed = []

    class FakeAgent:
        gemini = SimpleNamespace(close=lambda: closed.append(True))

        def run(self, question, workspace_id):
            calls.append((question, workspace_id))
            return ChatResponse(answer="Test result", latency_ms=1)

    monkeypatch.setattr(main, "AnalyticsReActAgent", FakeAgent)
    slots = app.state.chat_slots
    for _ in range(settings.max_concurrent_chats):
        assert slots.acquire(blocking=False)
    try:
        request = {"question": "Revenue?", "workspace_id": "sales"}
        headers = {"Authorization": "Bearer test-sales"}
        assert api.post("/chat", headers=headers, json=request).status_code == 429
    finally:
        for _ in range(settings.max_concurrent_chats):
            slots.release()
    response = api.post("/chat", headers=headers, json=request)
    assert response.status_code == 200
    assert response.json()["answer"] == "Test result"
    assert calls == [("Revenue?", "sales")]
    assert closed == [True]


def test_http_rate_limit_and_streamed_request_bound(monkeypatch):
    monkeypatch.setattr(settings, "requests_per_minute", 2)
    isolated = FastAPI()
    isolated.add_middleware(RequestLimitsMiddleware)

    @isolated.get("/test")
    def endpoint():
        return {"ok": True}

    with TestClient(isolated) as client:
        assert client.get("/test").status_code == 200
        assert client.get("/test").status_code == 200
        assert client.get("/test").status_code == 429

    monkeypatch.setattr(settings, "requests_per_minute", 10)

    @isolated.post("/test")
    async def read_body(request: Request):
        return {"size": len(await request.body())}

    with TestClient(isolated) as client:
        response = client.post("/test", content=iter([b"x" * 40000, b"x" * 40000]))
        assert response.status_code == 413
