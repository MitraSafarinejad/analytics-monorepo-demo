import pytest

from app.config import settings
from app.database import init_db
from app.services.ingestion_service import ingest_dataset, ingest_knowledge_document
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
