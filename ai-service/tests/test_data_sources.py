import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pydantic import SecretStr

from app.config import settings
from app.database import get_connection, init_db
from app.main import app
from app.services import sync_service as sync
from app.services.data_quality import parse_date, parse_number
from app.services.ingestion_service import ingest_dataset
from app.tools.query_tool import execute_sql_query


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    init_db()
    return tmp_path


def test_persian_values():
    assert parse_date("۱۴۰۳/۰۱/۰۱", "auto") == "2024-03-20"
    assert parse_date("٢٠٢٤/٣/٢٠", "gregorian") == "2024-03-20"
    assert parse_number("۱٬۲۳۴ تومان", "toman") == 12340
    with pytest.raises(ValueError, match="currency_mismatch"):
        parse_number("۱۰۰ ریال", "toman")
    with pytest.raises(ValueError):
        parse_date("۱۴۰۳/۱۳/۱", "auto")


def options():
    return {"roles": {"شماره_فاکتور": "invoice_id", "تاریخ": "transaction_date", "مبلغ": "revenue"}, "currency": "toman", "calendar": "auto", "required": ["تاریخ", "مبلغ"]}


def file_preview(content, source_id=None, workspace="default"):
    return sync.preview_file(workspace, "sales.csv", content.encode("utf-8"), None, None, source_id)


def commit(preview, **kwargs):
    return sync.commit_preview("default", preview["session_id"], {"name": "sales", "strategy": "incremental", "keys": ["شماره_فاکتور"], "options": options(), **kwargs})


def test_persian_incremental_and_idempotent(db):
    first = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,100\n002,1403/01/02,200\n")
    assert first["mapping"]["شماره_فاکتور"] == "invoice_id"
    result = commit(first)
    assert result["inserted"] == 2
    assert commit(first) == result
    source = result["source_id"]
    second = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,150\n002,1403/01/02,200\n003,1403/01/03,300\n", source)
    assert commit(second) == {"source_id": source, "inserted": 1, "updated": 1, "skipped": 1, "rejected": 0, "removed": 0, "row_count": 3}
    assert execute_sql_query('SELECT SUM("مبلغ") AS total FROM sales')["rows"] == [{"total": 6500}]
    assert len(sync.history("default", source)) == 2
    assert sync.list_sources("default")[0]["freshness"] == "manual"
    assert sync.list_sources("other") == []
    with pytest.raises(sync.SourceError):
        sync.history("other", source)


def test_validation_schema_and_rollback(db):
    first = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,100\n")
    source = commit(first)["source_id"]
    invalid = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/13/01,invalid\n002,1403/01/01,200\n", source)
    validation = sync.validate_preview("default", invalid["session_id"], options(), ["شماره_فاکتور"])
    assert validation["rejected"] == 1 and validation["valid"] == 1
    with pytest.raises(sync.SourceError):
        commit(invalid)
    changed = file_preview("شماره فاکتور,تاریخ,مبلغ,extra\n002,1403/01/01,200,x\n", source)
    with pytest.raises(sync.SourceError, match="ساختار"):
        commit(changed)
    conn = get_connection()
    conn.execute("CREATE TRIGGER prevent_update BEFORE UPDATE ON _meta_datasets BEGIN SELECT RAISE(ABORT, 'fail'); END")
    conn.commit()
    conn.close()
    valid = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,200\n", source)
    with pytest.raises(Exception, match="fail"):
        commit(valid)
    assert execute_sql_query('SELECT "مبلغ" FROM sales')["rows"] == [{"مبلغ": 1000}]
    assert len(list(Path(settings.upload_dir).rglob("*.csv"))) == 1


def test_excel_and_legacy_duplicate(db):
    workbook = Workbook()
    workbook.active.title = "اول"
    workbook.active.append(["name"])
    workbook.active.append(["a"])
    second = workbook.create_sheet("فروش")
    second.append(["شماره فاکتور", "مبلغ"])
    second.append(["۰۰۱", "۱۲۰۰"])
    stream = io.BytesIO()
    workbook.save(stream)
    preview = sync.preview_file("default", "book.xlsx", stream.getvalue(), "فروش", None, None)
    assert preview["sheets"] == ["اول", "فروش"] and preview["rows"][0][0] == "۰۰۱"
    content = b"id,amount\n001,120\n"
    assert ingest_dataset("data.csv", content)["id"] == ingest_dataset("data.csv", content)["id"]


def test_legacy_xls_and_windows_persian(db):
    fixture = Path(__file__).parent / "fixtures" / "persian-sales.xls"
    preview = sync.preview_file("default", fixture.name, fixture.read_bytes(), "Sales", None, None)
    assert preview["rows"] == [["001", "۱۲۰۰"]]
    assert preview["mapping"]["شماره_فاکتور"] == "invoice_id"
    # Windows-1256 uses Arabic yeh in older Persian exports.
    content = "تاريخ,مبلغ\n1403/01/01,100\n".encode("cp1256")
    preview = sync.preview_file("default", "old.csv", content, None, None, None)
    assert preview["mapping"] == {"تاریخ": "transaction_date", "مبلغ": "revenue"}


def test_duplicate_source_and_explicit_replacement(db):
    first = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,100\n002,1403/01/02,200\n")
    source = commit(first)["source_id"]
    reordered = file_preview("شماره فاکتور,تاریخ,مبلغ\n002,1403/01/02,200\n001,1403/01/01,100\n")
    with pytest.raises(sync.SourceError, match="قبلاً"):
        commit(reordered)
    replacement = file_preview("شماره فاکتور,تاریخ,مبلغ\n003,1403/01/03,500\n", source)
    result = commit(replacement, confirm_replace=True)
    assert result["removed"] == 2 and result["row_count"] == 1
    assert execute_sql_query('SELECT SUM("مبلغ") AS total FROM sales')["rows"] == [{"total": 5000}]


def test_snapshot_requires_confirmation_and_report_duplicates(db):
    preview = sync.preview_file("default", "plain.csv", b"value\n1\n1\n", None, None, None)
    result = sync.validate_preview("default", preview["session_id"], {"roles": {}}, [])
    assert result["possible_duplicates"] == 1
    request = {"name": "plain", "strategy": "snapshot", "keys": [], "options": {"roles": {}}}
    with pytest.raises(sync.SourceError, match="تأیید"):
        sync.commit_preview("default", preview["session_id"], request)
    assert sync.commit_preview("default", preview["session_id"], {**request, "confirm_snapshot": True})["row_count"] == 2


def test_existing_dataset_migration_preserves_data_and_fingerprint(db):
    raw = b"id,value\n001,42\n"
    dataset = ingest_dataset("legacy.csv", raw)
    conn = get_connection()
    try:
        # Simulate metadata from the pre-source-manager version.
        conn.execute("DELETE FROM _meta_import_fingerprints")
        conn.execute("DELETE FROM _meta_sync_runs")
        conn.execute("DELETE FROM _meta_data_sources")
        conn.execute("DELETE FROM _meta_migrations WHERE name IN ('data_sources_v1','source_fingerprints_v1')")
        conn.commit()
    finally:
        conn.close()
    init_db()
    init_db()
    assert len(sync.list_sources("default")) == 1
    assert ingest_dataset("legacy.csv", raw)["id"] == dataset["id"]
    assert execute_sql_query("SELECT value FROM legacy")["rows"] == [{"value": 42}]


def test_conflicting_identity_and_lease(db):
    first = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,100\n")
    source = commit(first)["source_id"]
    conflicting = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,200\n001,1403/01/01,300\n", source)
    with pytest.raises(sync.SourceError):
        commit(conflicting, allow_rejected=True)
    next_file = file_preview("شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,300\n", source)
    conn = get_connection()
    conn.execute("UPDATE _meta_data_sources SET lease_token='test',lease_until='9999-01-01' WHERE id=?", (source,))
    conn.commit(); conn.close()
    with pytest.raises(sync.SourceError, match="همگام‌سازی"):
        commit(next_file)
    assert execute_sql_query('SELECT "مبلغ" FROM sales')["rows"] == [{"مبلغ": 1000}]


def test_ai_suggestions_use_headers_and_allowlist(db, monkeypatch):
    from types import SimpleNamespace
    from app.services.gemini_service import GeminiService
    preview = sync.preview_file("default", "unclear.csv", b"unknown,other,amount\nPRIVATE_RECORD,abc,1\n", None, None, None)
    def generate(self, contents, system_instruction, **kwargs):
        assert "PRIVATE_RECORD" not in str(contents) and "abc" not in str(contents)
        assert "untrusted" in system_instruction
        return SimpleNamespace(text='{"unknown":"product","other":"execute_sql","amount":"cost","fictional":"branch"}')
    monkeypatch.setattr(GeminiService, "generate", generate)
    assert sync.suggest_mapping("default", preview["session_id"])["mapping"] == {"unknown": "product", "amount": "revenue"}


def test_google_connector_read_only_and_bounded_snapshot(monkeypatch):
    from app.services import connectors
    calls = []
    class Credentials:
        token = "test-token"
        def refresh(self, request):
            pass
    def get(path, token, params):
        assert token == "test-token"
        calls.append((path, params))
        if "/values/" in path:
            return {"values": [["id", "amount"], ["001", "۱۲۰ تومان"]]}
        return {"sheets": [{"properties": {"title": "داده فروش"}}]}
    monkeypatch.setattr(connectors, "sheets_account", lambda workspace: Credentials())
    monkeypatch.setattr(connectors, "_google_get", get)
    payload, config = connectors.fetch_sheets("default", {"spreadsheet_id": "abcdefghijkl"})
    assert config["sheet"] == "داده فروش" and calls[1][1]["valueRenderOption"] == "FORMATTED_VALUE"
    frame = connectors.SheetsConnector().read(payload, "snapshot.json", config).frame
    assert frame.iloc[0].tolist() == ["001", "۱۲۰ تومان"]
    with pytest.raises(Exception, match="لینک"):
        connectors.spreadsheet_id("https://attacker.invalid/spreadsheets/d/abcdefghijkl/edit")


def test_mocked_sheets_schedule_and_failed_validation(db, monkeypatch):
    from app.services import connectors
    state = {"rows": [["id", "amount"], ["001", "10"]]}
    def fetch(ws, config):
        assert ws == "default"
        return json.dumps({"rows": state["rows"], "sheets": ["Data"], "sheet": "Data"}).encode(), {"spreadsheet_id": "abcdefghijkl", "sheet": "Data"}
    monkeypatch.setattr(connectors, "fetch_sheets", fetch)
    preview = sync.preview_sheets("default", "https://docs.google.com/spreadsheets/d/abcdefghijkl/edit", None, None)
    source = sync.commit_preview("default", preview["session_id"], {"name": "external", "strategy": "incremental", "keys": ["id"], "options": {"roles": {"amount": "revenue"}, "currency": "rial"}, "interval_minutes": 60})["source_id"]
    state["rows"] = [["id", "amount"], ["001", "20"], ["002", "30"]]
    conn = get_connection()
    conn.execute("UPDATE _meta_data_sources SET next_sync_at='2000-01-01' WHERE id=?", (source,))
    conn.commit()
    conn.close()
    sync.run_due_sources()
    assert execute_sql_query("SELECT SUM(amount) AS total FROM external")["rows"] == [{"total": 50}]
    state["rows"] = [["id", "amount"], ["001", "oops"]]
    with pytest.raises(sync.SourceError):
        sync.synchronize("default", source)
    assert sync.history("default", source)[0]["status"] == "failed"
    assert execute_sql_query("SELECT SUM(amount) AS total FROM external")["rows"] == [{"total": 50}]
    sync.configure_source("default", source, disconnect=True)
    assert sync.list_sources("default")[0]["status"] == "disconnected"


def test_api_authorization_and_onboarding(db, monkeypatch):
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "workspace_api_keys", {"default": SecretStr("secret"), "other": SecretStr("other")})
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer secret"}
        preview = client.post("/sources/preview/file", files={"file": ("sales.csv", b"id,amount\n001,15\n")}, headers=headers).json()
        payload = {"session_id": preview["session_id"], "name": "orders", "options": {"roles": {"amount": "revenue"}, "currency": "rial"}, "keys": ["id"], "strategy": "incremental"}
        assert client.post("/sources/validate?workspace_id=other", json=payload, headers=headers).status_code == 403
        assert client.post("/sources/commit?workspace_id=other", json=payload, headers={"Authorization": "Bearer other"}).status_code == 404
        assert client.post("/sources/validate", json=payload, headers=headers).json()["valid"] == 1
        result = client.post("/sources/commit", json=payload, headers=headers)
        assert result.status_code == 200, result.text
        assert client.get("/sources", headers=headers).json()[0]["row_count"] == 1
        assert client.get("/sources").status_code == 401
