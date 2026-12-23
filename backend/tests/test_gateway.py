import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import GatewayUser, settings
from app.main import app
from app.security import hash_password
from app.services.ai_client import ai_client


@pytest.fixture()
def gateway(monkeypatch):
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "workspace_api_keys", {"sales": SecretStr("sales-service-key"), "hr": SecretStr("hr-service-key")})
    monkeypatch.setattr(settings, "gateway_users", {"analyst": GatewayUser(password_hash=hash_password("test-password"), workspaces=["sales"])})
    monkeypatch.setattr(settings, "gateway_requests_per_minute", 10000)
    requests = []

    def upstream(request: httpx.Request):
        requests.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "gemini_configured": True})
        assert request.headers["Authorization"] == "Bearer sales-service-key"
        if request.url.path == "/chat":
            return httpx.Response(200, json={"answer": "Test", "table": {"rows": [{"amount": 9007199254740993}]}})
        if request.url.path == "/datasets/upload":
            assert b"value\n1\n" in request.content
            assert b"sales" in request.content
            return httpx.Response(200, json={"table_name": "sales", "row_count": 1})
        if request.url.path == "/kb/documents":
            return httpx.Response(429, json={"detail": "Rate limited"}, headers={"Retry-After": "15"})
        return httpx.Response(200, json=[])

    monkeypatch.setattr(ai_client, "_client", httpx.AsyncClient(transport=httpx.MockTransport(upstream), base_url="http://ai-service"))
    with TestClient(app) as client:
        yield client, requests


def test_login_workspace_authorization_and_logout(gateway):
    client, requests = gateway
    assert client.get("/api/session").json()["authenticated"] is False
    assert client.get("/api/datasets?workspace_id=sales").status_code == 401
    assert client.post("/api/auth/login", json={"username": "analyst", "password": "wrong"}).status_code == 401
    response = client.post("/api/auth/login", json={"username": "analyst", "password": "test-password"})
    assert response.status_code == 200
    assert response.json()["workspaces"] == ["sales"]
    assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=strict" in response.headers["set-cookie"]
    assert "sales-service-key" not in response.text
    assert client.get("/api/session").json()["authenticated"] is True
    before = len(requests)
    assert client.get("/api/datasets?workspace_id=hr").status_code == 403
    assert client.post("/api/chat", json={"workspace_id": "hr", "question": "Salary?"}).status_code == 403
    assert client.post("/api/datasets/upload", data={"workspace_id": ""}, files={"file": ("data.csv", b"value\n1\n")}).status_code == 400
    assert len(requests) == before
    assert client.get("/api/datasets?workspace_id=Sales").status_code == 200
    assert requests[-1].url.params["workspace_id"] == "sales"
    response = client.post("/api/chat", json={"workspace_id": "sales", "question": "Total?"})
    assert response.json()["table"]["rows"][0]["amount"] == "9007199254740993"
    assert json.loads(requests[-1].content)["workspace_id"] == "sales"
    assert client.post("/api/datasets/upload", data={"workspace_id": "sales"}, files={"file": ("data.csv", b"value\n1\n")}).status_code == 200
    limited = client.get("/api/kb/documents?workspace_id=sales")
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "15"
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/datasets?workspace_id=sales").status_code == 401


def test_origin_and_upload_limit(gateway, monkeypatch):
    client, requests = gateway
    assert client.post("/api/auth/login", headers={"Origin": "https://untrusted.invalid"}, json={"username": "analyst", "password": "test-password"}).status_code == 403
    assert client.post("/api/auth/login", json={"username": "analyst", "password": "test-password"}).status_code == 200
    monkeypatch.setattr(settings, "max_upload_size_mb", 1)
    before = len(requests)
    oversized = client.post("/api/datasets/upload", data={"workspace_id": "sales"}, files={"file": ("large.csv", b"x" * (1024 * 1024 + 1))})
    assert oversized.status_code == 413
    assert len(requests) == before


def test_demo_mode(monkeypatch):
    monkeypatch.setattr(settings, "auth_required", False)
    monkeypatch.setattr(settings, "workspace_api_keys", {})
    monkeypatch.setattr(settings, "gateway_users", {})
    monkeypatch.setattr(settings, "demo_workspaces", ["default"])
    monkeypatch.setattr(ai_client, "_client", httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[])), base_url="http://ai-service"))
    with TestClient(app) as client:
        assert client.get("/api/session").json()["workspaces"] == ["default"]
        assert client.get("/api/datasets?workspace_id=default").status_code == 200
        assert client.get("/api/datasets?workspace_id=other").status_code == 403


def test_source_routes_workspace_and_file_limit(gateway, monkeypatch):
    client, requests = gateway
    assert client.get("/api/sources?workspace_id=sales").status_code == 401
    assert client.post("/api/auth/login", json={"username": "analyst", "password": "test-password"}).status_code == 200
    before = len(requests)
    assert client.post("/api/sources/1/sync?workspace_id=hr", json={}).status_code == 403
    assert client.get("/api/sources/1/history?workspace_id=hr").status_code == 403
    assert len(requests) == before
    assert client.post("/api/sources/preview/file", files={"file": ("workbook.xls", b"file")}, data={"workspace_id": "sales", "sheet": "Sales"}).status_code == 200
    assert requests[-1].url.path == "/sources/preview/file" and b"Sales" in requests[-1].content
    assert client.post("/api/sources/1/schedule?workspace_id=sales", json={"interval_minutes": 60}).status_code == 200
    assert requests[-1].url.params["workspace_id"] == "sales"
    assert client.post("/api/sources/unknown?workspace_id=sales", json={}).status_code == 404
    monkeypatch.setattr(settings, "max_upload_size_mb", 1)
    assert client.post("/api/sources/preview/file", files={"file": ("large.csv", b"x" * (1024 * 1024 + 1))}, data={"workspace_id": "sales"}).status_code == 413


def test_metrics_routes_authorize_and_allowlist(gateway):
    client, requests = gateway
    assert client.get("/api/metrics/dashboard?workspace_id=sales").status_code == 401
    assert client.post("/api/auth/login", json={"username": "analyst", "password": "test-password"}).status_code == 200
    before = len(requests)
    assert client.get("/api/metrics/dashboard?workspace_id=hr").status_code == 403
    assert client.post("/api/metrics/config?workspace_id=hr", json={}).status_code == 403
    assert client.get("/api/metrics/arbitrary?workspace_id=sales").status_code == 404
    assert len(requests) == before
    assert client.get("/api/metrics/series?workspace_id=sales&start=2024-01-01&end=2024-01-31&sql=DROP").status_code == 200
    assert requests[-1].url.path == "/metrics/series"
    assert requests[-1].url.params["workspace_id"] == "sales" and "sql" not in requests[-1].url.params
    assert client.post("/api/metrics/config?workspace_id=sales", json={"display_currency": "rial"}).status_code == 200
