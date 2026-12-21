import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.database import WorkspaceIDError, init_db
from app.main import app
from app.services.ingestion_service import ingest_dataset, ingest_knowledge_document, list_datasets, list_kb_documents
from app.services.retrieval_service import search_knowledge_chunks
from app.tools import query_tool
from app.tools.chart_tool import build_chart_config
from app.tools.knowledge_tool import search_knowledge_base
from app.tools.query_tool import SQLSecurityError, execute_sql_query, validate_and_rewrite_sql
from app.tools.schema_tool import get_database_schema
from app.tools.verification_tool import verify_grounded_answer


@pytest.fixture()
def seeded_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "tools_test.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    init_db()

    orders_csv = (
        b"order_id,customer_id,order_date,region,revenue,status\n"
        b"1,101,2026-07-05,North,1200,completed\n"
        b"2,102,2026-07-18,South,900,completed\n"
        b"3,101,2026-08-10,North,1500,completed\n"
        b"4,103,2026-08-22,South,600,refunded\n"
    )
    customers_csv = (
        b"customer_id,segment\n"
        b"101,Enterprise\n"
        b"102,SMB\n"
        b"103,SMB\n"
    )
    kb_md = (
        b"# KPI Definitions\n\n"
        b"Net Revenue is the sum of revenue for orders with status = 'completed'.\n"
        b"Refunded orders must be excluded from Net Revenue.\n"
    )

    ingest_dataset("orders.csv", orders_csv, workspace_id="default")
    ingest_dataset("customers.csv", customers_csv, workspace_id="default")
    ingest_knowledge_document("kpi_rules.md", kb_md, workspace_id="default")
    # Another workspace to test strict isolation
    ingest_dataset("secret_hr.csv", b"emp_id,salary\n1,99999\n", workspace_id="other_ws")
    return tmp_path


def test_knowledge_base_bm25_search(seeded_workspace):
    res = search_knowledge_base("How is Net Revenue defined and what about refunded orders?")
    assert res["status"] == "success"
    assert res["match_count"] >= 1
    assert res["passages"][0]["filename"] == "kpi_rules.md"
    assert "completed" in res["passages"][0]["content"]


def test_schema_inspection_and_join_detection(seeded_workspace):
    schema = get_database_schema(workspace_id="default")
    assert schema["status"] == "success"
    table_names = {t["table_name"] for t in schema["tables"]}
    assert table_names == {"orders", "customers"}
    assert "secret_hr" not in table_names
    assert any(j["column"] == "customer_id" for j in schema["potential_joins"])


@pytest.mark.parametrize(
    "unsafe_sql",
    [
        "DROP TABLE orders",
        "DELETE FROM orders WHERE order_id = 1",
        "UPDATE orders SET revenue = 0",
        "INSERT INTO orders VALUES (9, 101, '2026-09-01', 'East', 100, 'completed')",
        "SELECT * FROM orders; DROP TABLE orders;",
        "PRAGMA table_info(orders)",
        "SELECT * FROM _meta_datasets",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM secret_hr",  # cross-workspace table!
        "WITH secret_hr AS (SELECT * FROM orders) SELECT * FROM main.secret_hr",
        "SELECT * FROM secret_hr WHERE EXISTS (WITH secret_hr AS (SELECT * FROM orders) SELECT * FROM secret_hr)",
        "WITH _meta_datasets AS (SELECT * FROM orders) SELECT * FROM main._meta_datasets",
        "WITH unused AS (SELECT * FROM secret_hr) SELECT * FROM orders",
        "SELECT * FROM orders, pragma_table_info('secret_hr')",
        "SELECT * FROM orders, pragma_database_list()",
        "SELECT * FROM orders JOIN temp.orders AS hidden",
    ],
)
def test_sql_security_blocks_unsafe_queries(seeded_workspace, unsafe_sql):
    with pytest.raises(SQLSecurityError):
        validate_and_rewrite_sql(unsafe_sql, workspace_id="default")


def test_safe_sql_with_cte_limit_and_summary(seeded_workspace):
    sql = """
    WITH completed_orders AS (
        SELECT region, revenue FROM orders WHERE status = 'completed'
    )
    SELECT region, SUM(revenue) AS net_revenue
    FROM completed_orders
    GROUP BY region
    ORDER BY net_revenue DESC
    """
    res = execute_sql_query(sql, workspace_id="default")
    assert res["status"] == "success"
    assert "LIMIT 100" in res["sql"].upper()
    assert res["row_count"] == 2
    assert res["numeric_summary"]["net_revenue"]["sum"] == 3600.0


@pytest.mark.parametrize("sql", [
    'WITH "Current" AS (SELECT * FROM main.orders) SELECT COUNT(*) AS n FROM "CURRENT"',
    "SELECT COUNT(*) AS n FROM orders",
    "WITH secret_hr AS (SELECT * FROM orders) SELECT COUNT(*) AS n FROM secret_hr",
    "WITH a AS (SELECT * FROM orders), b AS (SELECT * FROM a) SELECT COUNT(*) AS n FROM b",
    "WITH a(id) AS (SELECT order_id FROM orders) SELECT COUNT(id) AS n FROM a",
])
def test_safe_cte_resolution_and_count(seeded_workspace, sql):
    res = execute_sql_query(sql)
    assert res["status"] == "success", res
    assert res["rows"] == [{"n": 4}]


@pytest.mark.parametrize("sql", [
    "SELECT salary FROM secret_hr",
    "SELECT COUNT(*) AS n FROM secret_hr",
    "SELECT * FROM _meta_kb_chunks",
    "SELECT load_extension('untrusted') FROM orders",
])
def test_sqlite_authorizer_blocks_reads_even_if_ast_validation_is_bypassed(seeded_workspace, monkeypatch, sql):
    allowed_tables = query_tool._get_allowed_tables("default")
    monkeypatch.setattr(query_tool, "_validate_and_rewrite_sql", lambda *args: (sql, allowed_tables, False))
    res = execute_sql_query(sql)
    assert res["status"] == "error"
    assert res["error_type"] == "security_or_validation"


@pytest.mark.parametrize("clause", ["", "LIMIT -1", "LIMIT 99", "LIMIT 1+99"])
def test_global_sql_row_limit_cannot_be_overridden(seeded_workspace, monkeypatch, clause):
    monkeypatch.setattr(settings, "sql_row_limit", 2)
    res = execute_sql_query(f"SELECT * FROM orders {clause}", row_limit=100)
    assert res["status"] == "success", res
    assert res["row_count"] == 2


def test_sql_query_deadline(seeded_workspace, monkeypatch):
    monkeypatch.setattr(settings, "sql_query_timeout_seconds", 0.01)
    res = execute_sql_query("""
        WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 1000000000)
        SELECT SUM(i) FROM n, orders
    """)
    assert res["status"] == "error"
    assert res["error_type"] == "query_timeout"
    assert execute_sql_query("SELECT COUNT(*) AS n FROM orders")["status"] == "success"


def test_sql_value_size_limit(seeded_workspace, monkeypatch):
    monkeypatch.setattr(settings, "sql_max_value_bytes", 10000)
    res = execute_sql_query("SELECT length(randomblob(20000)) FROM orders")
    assert res["status"] == "error"
    assert res["error_type"] == "resource_limit"


def test_workspace_id_is_consistent_across_tools(seeded_workspace):
    workspace = "Sales_گروه"
    dataset = ingest_dataset("sales.csv", b"revenue\n123\n", workspace)
    document = ingest_knowledge_document("rules.md", b"Special revenue definition.", workspace)
    assert dataset["workspace_id"] == document["workspace_id"] == workspace.lower()
    assert list_datasets(workspace)[0]["id"] == dataset["id"]
    assert list_kb_documents(workspace)[0]["id"] == document["id"]
    assert get_database_schema(workspace)["workspace_id"] == workspace.lower()
    assert search_knowledge_chunks("revenue", workspace)[0]["filename"] == "rules.md"
    assert search_knowledge_chunks("Special", "default") == []
    assert execute_sql_query("SELECT SUM(revenue) AS total FROM sales", workspace)["rows"] == [{"total": 123}]
    assert execute_sql_query("SELECT * FROM sales", "default")["status"] == "error"


@pytest.mark.parametrize("workspace", ["", "../default", "de fault", "/", "   "])
def test_invalid_workspace_does_not_fall_back_to_default(seeded_workspace, workspace):
    with pytest.raises(WorkspaceIDError):
        ingest_dataset("invalid.csv", b"value\n1\n", workspace)
    with pytest.raises(WorkspaceIDError):
        list_datasets(workspace)
    with pytest.raises(WorkspaceIDError):
        search_knowledge_chunks("revenue", workspace)
    res = execute_sql_query("SELECT * FROM orders", workspace)
    assert res["status"] == "error"
    assert res["error_type"] == "security_or_validation"


def test_invalid_workspace_http_requests(seeded_workspace):
    with TestClient(app) as client:
        for path in ("/datasets", "/kb/documents", "/schema"):
            assert client.get(path, params={"workspace_id": "../default"}).status_code == 400
        assert client.post("/chat", json={"question": "Revenue?", "workspace_id": "de fault"}).status_code == 400
        for workspace in ("", "../default"):
            for path, file in (
                ("/datasets/upload", ("bad.csv", b"revenue\n1\n", "text/csv")),
                ("/kb/upload", ("bad.txt", b"Revenue definition", "text/plain")),
            ):
                response = client.post(path, files={"file": file}, data={"workspace_id": workspace})
                assert response.status_code == 400
        response = client.post("/datasets/upload", files={"file": ("valid.csv", b"n\n1\n", "text/csv")})
        assert response.status_code == 200
        assert response.json()["workspace_id"] == "default"


def test_smart_charts_pivot_and_doughnut_rollup():
    rows = [
        {"month": "2026-07", "region": "North", "revenue": 1200},
        {"month": "2026-07", "region": "South", "revenue": 900},
        {"month": "2026-08", "region": "North", "revenue": 1500},
        {"month": "2026-08", "region": "South", "revenue": 1100},
    ]
    res = build_chart_config(
        rows=rows,
        chart_type="grouped_bar",
        title="Monthly Revenue by Region",
        x_column="month",
        y_columns=["revenue"],
        series_column="region",
    )
    assert res["status"] == "success"
    assert res["series_count"] == 2
    assert res["chart_config"]["data"]["labels"] == ["2026-07", "2026-08"]

    # Doughnut auto-rollup when > 8 slices
    many_rows = [{"cat": f"C{i}", "val": 100 - i} for i in range(12)]
    pie_res = build_chart_config(
        rows=many_rows,
        chart_type="doughnut",
        title="Category Share",
        x_column="cat",
        y_columns=["val"],
    )
    assert pie_res["status"] == "success"
    assert len(pie_res["chart_config"]["data"]["labels"]) == 8
    assert pie_res["chart_config"]["data"]["labels"][-1] == "Other"


def test_chart_missing_values_and_overflow_series():
    rows = [{"month": "July", "region": "A", "value": None}, {"month": "August", "region": "B", "value": 2}]
    result = build_chart_config(rows, "line", "Values", "month", ["value"], "region")
    assert result["status"] == "success"
    assert result["chart_config"]["data"]["datasets"][0]["data"] == [None, None]
    assert result["chart_config"]["data"]["datasets"][1]["data"] == [None, 2]
    too_many = [{"month": "July", "region": str(i), "value": i} for i in range(9)]
    assert build_chart_config(too_many, "line", "Values", "month", ["value"], "region")["status"] == "error"
    duplicate = [{"month": "July", "region": "A", "value": 1}] * 2
    assert build_chart_config(duplicate, "line", "Values", "month", ["value"], "region")["status"] == "error"


def test_join_detection_avoids_many_to_many(seeded_workspace):
    ingest_dataset("shipments.csv", b"region,value\nNorth,1\nNorth,2\nSouth,3\n")
    result = get_database_schema()
    assert not any(j["column"] == "region" for j in result["potential_joins"])


def test_verification_tool_grounding(seeded_workspace):
    sql_res = execute_sql_query(
        "SELECT SUM(revenue) AS net_revenue FROM orders WHERE status = 'completed'",
        workspace_id="default",
    )
    ok = verify_grounded_answer(
        draft_answer="Total Net Revenue is 3,600 across completed orders.",
        sql_results=[sql_res],
        kb_passages=[{"content": "Net Revenue excludes refunded orders."}],
        has_kb_documents=True,
    )
    assert ok["grounded"] is True

    bad = verify_grounded_answer(
        draft_answer="Total Net Revenue is 9,999 across completed orders.",
        sql_results=[sql_res],
        kb_passages=[{"content": "Net Revenue excludes refunded orders."}],
        has_kb_documents=True,
    )
    assert bad["grounded"] is False
    assert len(bad["warnings"]) >= 1


def _percent_and_abbrev_sql_results():
    return [
        {
            "status": "success",
            "rows": [{"growth_ratio": 0.152, "revenue": 78234}, {"order_count": 28500}],
            "numeric_summary": {},
        }
    ]


def test_verification_accepts_percent_and_abbreviated_claims():
    res = verify_grounded_answer(
        draft_answer="Growth is 15.2%, revenue is $78.2k, and there were 28.5k orders.",
        sql_results=_percent_and_abbrev_sql_results(),
        kb_passages=[],
    )
    assert res["grounded"] is True
    assert res["warnings"] == []


def test_verification_still_flags_unsupported_percent_and_abbreviation():
    res = verify_grounded_answer(
        draft_answer="Growth is 45% and revenue is 9.9k.",
        sql_results=_percent_and_abbrev_sql_results(),
        kb_passages=[],
    )
    assert res["grounded"] is False
    assert len(res["warnings"]) >= 1


@pytest.mark.parametrize("answer", ["Revenue is 7.", "Revenue is 2025.", "Revenue is 101.", "Revenue is 200 and profit is 100."])
def test_verification_checks_small_numbers_years_and_metric_association(answer):
    results = [{"status": "success", "rows": [{"revenue": 100, "profit": 200}]}]
    assert not verify_grounded_answer(answer, results, [])["grounded"]


def test_persian_numeric_grounding():
    results = _percent_and_abbrev_sql_results()
    answer = "رشد ۱۵٫۲٪، درآمد ۷۸٫۲ هزار و تعداد سفارش‌ها ۲۸٬۵۰۰ است."
    assert verify_grounded_answer(answer, results, [])["grounded"]
    assert not verify_grounded_answer("رشد ۷٫۵٪", results, [])["grounded"]
    many_metrics = [{"status": "success", "rows": [{"net_revenue": 292558.96, "order_count": 160}]}]
    assert verify_grounded_answer("درآمد خالص کل سفارش‌ها: ۲۹۲٬۵۵۸٫۹۶ و تعداد سفارش‌ها: ۱۶۰", many_metrics, [])["grounded"]


def test_kb_only_answer_and_missing_evidence():
    passages = [{"content": "The target margin is 55%."}]
    assert verify_grounded_answer("Target margin is 55%.", [], passages)["grounded"]
    assert not verify_grounded_answer("Target margin is 45%.", [], passages)["grounded"]
    assert not verify_grounded_answer("Revenue is 55%.", [], passages)["grounded"]
    assert not verify_grounded_answer("Revenue is 900000.", [], [])["grounded"]


def test_date_claims_are_linked_to_rows():
    results = [{"status": "success", "rows": [{"month": "2026-07", "revenue": 100}, {"month": "2026-08", "revenue": 200}]}]
    assert verify_grounded_answer("Revenue is 100 in 2026-07.", results, [])["grounded"]
    assert not verify_grounded_answer("Revenue is 200 in 2026-07.", results, [])["grounded"]
    assert not verify_grounded_answer("Revenue is 200 in 2026-09.", results, [])["grounded"]
    assert verify_grounded_answer("Revenue was 100 in July 2026.", results, [])["grounded"]
    assert not verify_grounded_answer("Revenue was 2026.", results, [])["grounded"]


def test_grounding_completed_orders_and_document_citations():
    result = {"status": "success", "rows": [{"month": "2026-10", "net_revenue": 22867.24, "completed_order_count": 21}]}
    passages = [{"filename": "rules.md", "chunk_index": 0, "source": "rules.md#chunk=1", "content": "## 1. Net Revenue\nExclude refunded orders."}]
    answer = "Net Revenue dropped to $22,867.24 (21 completed orders) in October 2026.\nSource: rules.md (Chunk 1, \"1. Net Revenue\")."
    assert verify_grounded_answer(answer, [result], passages, True)["grounded"]


def test_limited_rows_do_not_supply_full_totals(seeded_workspace):
    result = execute_sql_query("SELECT revenue FROM orders ORDER BY revenue DESC LIMIT 2")
    assert result["result_limited"] is True
    assert result["numeric_summary"] == {}
    assert not verify_grounded_answer("Total revenue is 2700.", [result], [])["grounded"]
    capped = execute_sql_query("SELECT revenue FROM orders ORDER BY revenue DESC", row_limit=2)
    assert capped["truncated"] and capped["result_limited"]
    assert capped["numeric_summary"] == {}
    nested = execute_sql_query("SELECT revenue FROM (SELECT revenue FROM orders ORDER BY revenue DESC LIMIT 2)")
    assert nested["result_limited"] and nested["numeric_summary"] == {}
    aggregate = execute_sql_query("SELECT SUM(revenue) AS total_revenue FROM orders")
    assert verify_grounded_answer("Total revenue is 4200.", [aggregate], [])["grounded"]


def test_null_metrics_and_percentage_units():
    results = [{"status": "success", "rows": [{"revenue": None, "profit": 200}]}]
    assert not verify_grounded_answer("Revenue is 200.", results, [])["grounded"]
    assert not verify_grounded_answer("Profit is 200%.", results, [])["grounded"]
    assert not verify_grounded_answer("Profit is 200.", [{"status": "success", "rows": [{"revenue": 200}]}], [])["grounded"]


def test_numeric_summary_preserves_large_integers(seeded_workspace):
    result = execute_sql_query("SELECT 9007199254740993 AS amount FROM orders")
    assert result["numeric_summary"]["amount"]["sum"] == 36028797018963972


def test_query_rejects_ambiguous_result_columns(seeded_workspace):
    result = execute_sql_query("SELECT order_id AS x, revenue AS X FROM orders")
    assert result["status"] == "error"
    assert "unique" in result["error"]
