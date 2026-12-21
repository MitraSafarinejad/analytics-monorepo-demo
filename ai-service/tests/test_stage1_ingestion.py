import io
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.config import settings
from app.database import get_connection, init_db
from app.services.ingestion_service import IngestionError, ingest_dataset, ingest_knowledge_document, list_datasets
from app.services.retrieval_service import search_knowledge_chunks
from app.tools.query_tool import execute_sql_query


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "test.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    init_db()
    return tmp_path


def test_csv_preserves_identifiers_and_original_columns(workspace):
    content = "customer_id,مبلغ فروش,a-b,a b,a_b_2,note\n001,100,1,2,3,NA\n002,200,4,5,6,\n".encode()
    dataset = ingest_dataset("sales.csv", content)
    names = [column["name"] for column in dataset["columns"]]
    assert len(names) == len(set(names)) == 6
    assert dataset["columns"][1]["original_name"] == "مبلغ فروش"
    assert names[1] == "مبلغ_فروش"
    result = execute_sql_query('SELECT customer_id, "مبلغ_فروش", note FROM sales ORDER BY customer_id')
    assert result["rows"] == [{"customer_id": "001", "مبلغ_فروش": 100, "note": "NA"},
                              {"customer_id": "002", "مبلغ_فروش": 200, "note": None}]


def test_invalid_dates_preserve_original_values(workspace):
    data = ingest_dataset("dates.csv", b"delivery_date\n2026-01-01\n2026-01-02\nINVALID\n")
    assert data["columns"][0]["warnings"]
    assert execute_sql_query("SELECT delivery_date FROM dates")["rows"][-1]["delivery_date"] == "INVALID"


def test_persian_identifier_leading_zeros(workspace):
    ingest_dataset("identifiers.csv", "شناسه مشتری,مبلغ\n۰۰۱,150\n۰۰۲,200\n".encode())
    result = execute_sql_query('SELECT "شناسه_مشتری" FROM identifiers ORDER BY "شناسه_مشتری"')
    assert result["rows"] == [{"شناسه_مشتری": "۰۰۱"}, {"شناسه_مشتری": "۰۰۲"}]


def test_large_integer_with_missing_value_is_not_rounded(workspace):
    ingest_dataset("numbers.csv", b"amount,label\n9007199254740993,a\n,b\n")
    assert execute_sql_query("SELECT amount FROM numbers ORDER BY label")["rows"] == [
        {"amount": 9007199254740993}, {"amount": None}
    ]


def test_xlsx_import_and_legacy_format(workspace):
    workbook = Workbook()
    workbook.active.append(["customer_id", "revenue"])
    workbook.active.append(["001", 125])
    workbook.active.append([2, 75])
    workbook.active["A3"].number_format = "000"
    stream = io.BytesIO()
    workbook.save(stream)
    ingest_dataset("sales.xlsx", stream.getvalue())
    assert execute_sql_query("SELECT * FROM sales")["rows"] == [{"customer_id": "001", "revenue": 125}, {"customer_id": "002", "revenue": 75}]
    with pytest.raises(IngestionError, match="Legacy XLS"):
        ingest_dataset("old.xls", b"old")


def test_dataset_transaction_rolls_back_table_and_upload(workspace):
    conn = get_connection()
    try:
        conn.execute("CREATE TRIGGER reject_dataset BEFORE INSERT ON _meta_datasets BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(Exception, match="test failure"):
        ingest_dataset("failed.csv", b"value\n1\n")
    assert not list_datasets()
    assert not list(Path(settings.upload_dir).rglob("*.csv"))
    conn = get_connection(read_only=True)
    try:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='failed'").fetchone()
    finally:
        conn.close()


def test_persian_search_and_existing_index_migration(workspace):
    document = "تعريف كسب‌وكار: درآمد خالص براي سال ۱۴۰۵ محاسبه مي‌شود."
    ingest_knowledge_document("rules.txt", document.encode())
    result = search_knowledge_chunks("کسب و کار 1405")
    assert result and result[0]["content"] == document
    assert result[0]["source"] == "rules.txt#chunk=1"
    conn = get_connection()
    try:
        conn.execute("UPDATE _meta_kb_chunks_fts SET content = ?", (document,))
        conn.execute("DELETE FROM _meta_migrations WHERE name = 'normalized_fts_v1'")
        conn.commit()
    finally:
        conn.close()
    init_db()
    assert search_knowledge_chunks("کسب و کار ۱۴۰۵")[0]["match_method"] == "fts5_bm25"


def test_knowledge_search_deduplicates_and_ranks(workspace):
    ingest_knowledge_document("revenue.txt", b"Net revenue excludes refunded orders.")
    ingest_knowledge_document("duplicate.txt", b"Net revenue excludes refunded orders.")
    ingest_knowledge_document("unrelated.txt", b"Revenue is an accounting concept.")
    results = search_knowledge_chunks("net revenue refunded orders", top_k=8)
    assert len(results) == 1
    assert "refunded" in results[0]["content"]


def test_row_limit_and_knowledge_rollback(workspace, monkeypatch):
    monkeypatch.setattr(settings, "max_dataset_rows", 2)
    with pytest.raises(IngestionError, match="row or column limit"):
        ingest_dataset("too_many.csv", b"value\n1\n2\n3\n")
    conn = get_connection()
    try:
        conn.execute("CREATE TRIGGER reject_chunk BEFORE INSERT ON _meta_kb_chunks BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(Exception, match="test failure"):
        ingest_knowledge_document("failed.txt", b"Business rule")
    assert not list(Path(settings.upload_dir).rglob("*.txt"))
    assert search_knowledge_chunks("business rule") == []
