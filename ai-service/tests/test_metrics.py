from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import settings
from app.models import DashboardSettings
from app.database import init_db, get_connection
from app.main import app
from app.services.ingestion_service import ingest_dataset, ingest_knowledge_document
from app.services.metrics_engine import dashboard, parse_range_date, source_status, filter_token
from app.services.semantic_layer import save_settings, MetricsError


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "metrics.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    init_db()


def values(report):
    return {metric["id"]: metric["value"] for metric in report["metrics"]}


def test_sample_metrics_and_validated_join(db):
    sample = Path(__file__).resolve().parents[2] / "sample-data"
    for file in ("orders.csv", "products.csv", "customers.csv"):
        ingest_dataset(file, (sample / file).read_bytes())
    ingest_knowledge_document("business_kpi_rules.md", (sample / "business_kpi_rules.md").read_bytes())
    report = dashboard("default", "2026-07-01", "2026-12-31", today=date(2026, 12, 31))
    conn = get_connection(True)
    try:
        expected = conn.execute("SELECT SUM(order_amount),COUNT(DISTINCT order_id),SUM(CASE WHEN status='completed' THEN order_amount ELSE 0 END) FROM orders").fetchone()
        profit = conn.execute("SELECT SUM(o.order_amount-o.quantity*p.unit_cost) FROM orders o JOIN products p ON p.product_id=o.product_id WHERE o.status='completed'").fetchone()[0]
    finally:
        conn.close()
    actual = values(report)
    assert actual["total_sales"] == pytest.approx(expected[0])
    assert actual["order_count"] == expected[1]
    assert actual["net_revenue"] == pytest.approx(expected[2])
    assert actual["gross_profit"] == pytest.approx(profit)
    assert actual["net_profit"] is None
    assert {item["dimension"] for item in report["relationships"]} == {"product", "customer"}
    assert "category" in report["breakdowns"]


def test_invoice_repeated_amount_requires_confirmation_and_no_double_count(db):
    dataset = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,product_id,quantity\nA,2026-01-01,100,P,1\nA,2026-01-01,100,Q,2\nB,2026-01-02,50,P,1\n")
    report = dashboard("default", "2026-01-01", "2026-01-02")
    assert values(report)["total_sales"] is None
    assert values(report)["order_count"] == 2
    save_settings("default", DashboardSettings(dataset_id=dataset["id"], amount_grain="invoice", legacy_currency="rial"))
    report = dashboard("default", "2026-01-01", "2026-01-02")
    assert values(report)["total_sales"] == 150
    assert values(report)["products_sold"] == 4
    assert all(entry["values"]["total_sales"] is None for entry in report["breakdowns"]["product"]["rows"])
    assert values(dashboard("default", "2026-01-01", "2026-01-02", dimension="product", value=filter_token("default", "product", "P")))["total_sales"] is None
    save_settings("default", DashboardSettings(dataset_id=dataset["id"], amount_grain="line", legacy_currency="rial"))
    assert values(dashboard("default"))["total_sales"] == 250


def test_invalid_join_cardinality_is_rejected(db):
    ingest_dataset("sales.csv", b"order_id,order_date,order_amount,product_id,quantity\n1,2026-01-01,100,P,2\n2,2026-01-02,200,Q,1\n")
    ingest_dataset("catalog.csv", b"product_id,product_name,category,unit_cost\nP,one,Cat,10\nP,duplicate,Cat,10\nQ,two,Cat,20\n")
    report = dashboard("default")
    assert values(report)["total_sales"] == 300
    assert values(report)["total_cost"] is None
    assert not report["relationships"] and report["warnings"]


def test_period_comparison_currency_and_zero_denominator(db):
    dataset = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,status,cost,customer_id\n1,2024-03-18,0,completed,0,A\n2,2024-03-19,0,completed,0,B\n3,2024-03-20,10,completed,4,A\n4,2024-03-21,20,completed,5,C\n")
    save_settings("default", DashboardSettings(dataset_id=dataset["id"], net_mode="completed", cost_mode="cogs_total", legacy_currency="toman"))
    assert parse_range_date("۱۴۰۳/۰۱/۰۱", "jalali") == date(2024, 3, 20)
    report = dashboard("default", "۱۴۰۳/۰۱/۰۱", "۱۴۰۳/۰۱/۰۲", "jalali", today=date(2024, 3, 21))
    current = values(report)
    assert current["total_sales"] == 300 and current["net_revenue"] == 300
    assert current["gross_profit"] == 210 and current["gross_margin"] == 70
    sales = next(item for item in report["metrics"] if item["id"] == "total_sales")
    assert sales["unit"] == "rial" and sales["previous"] == 0 and sales["change"] == 300 and sales["change_percent"] is None
    assert report["period"]["previous_start"] == "2024-03-18"
    assert len(report["series"]["points"]) == 2
    incomplete = dashboard("default", "2024-03-20", "2024-03-23", today=date(2024, 3, 21))
    assert incomplete["period"]["incomplete"] and incomplete["period"]["end"] == "2024-03-21"
    assert incomplete["period"]["previous_start"] == "2024-03-16" and incomplete["period"]["previous_end"] == "2024-03-17"
    assert not incomplete["period"]["comparison_available"]


def test_missing_data_and_unavailable_metrics(db):
    assert all(item["value"] is None for item in dashboard("default")["metrics"])
    ingest_dataset("unknown.csv", b"order_amount,customer_id\n12,A\n,B\n")
    result = dashboard("default")
    assert values(result)["total_sales"] is None
    assert values(result)["unique_customers"] == 2
    assert result["period"]["start"] is None
    assert not result["pages"]["finance"]


def test_customer_history_and_net_profit_requires_explicit_complete_cost(db):
    data = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,cost,customer_id,status\n1,2024-01-01,10,2,A,completed\n2,2024-03-01,20,5,A,completed\n3,2024-03-02,30,6,B,completed\n4,2024-03-03,40,8,B,completed\n")
    save_settings("default", DashboardSettings(dataset_id=data["id"], net_mode="completed", cost_mode="all_expenses", legacy_currency="rial"))
    report = dashboard("default", "2024-03-01", "2024-03-03")
    assert values(report)["new_customers"] == 1 and values(report)["returning_customers"] == 1
    assert values(report)["purchase_frequency"] == 1.5 and values(report)["net_profit"] is None
    save_settings("default", DashboardSettings(dataset_id=data["id"], net_mode="completed", cost_mode="all_expenses", legacy_currency="rial", all_expenses_confirmed=True))
    assert values(dashboard("default", "2024-03-01", "2024-03-03"))["net_profit"] == 71


def test_workspace_isolation_and_freshness(db, monkeypatch):
    data = ingest_dataset("sales.csv", b"order_amount,order_id\n10,1\n", "default")
    ingest_dataset("other.csv", b"order_amount,order_id\n999,1\n", "other")
    with pytest.raises(MetricsError):
        save_settings("other", DashboardSettings(dataset_id=data["id"]))
    conn = get_connection()
    try:
        conn.execute("UPDATE _meta_data_sources SET interval_minutes=60,last_success_at='2020-01-01T00:00:00+00:00',last_error='خطا' WHERE workspace_id='default'")
        conn.commit()
        assert source_status(conn, "default")["sources"][0]["state"] == "failed"
        assert source_status(conn, "default")["sources"][0]["stale"]
    finally:
        conn.close()
    monkeypatch.setattr(settings, "auth_required", True)
    monkeypatch.setattr(settings, "workspace_api_keys", {"default": SecretStr("secret"), "other": SecretStr("other")})
    with TestClient(app) as client:
        assert client.get("/metrics/dashboard").status_code == 401
        headers = {"Authorization": "Bearer secret"}
        assert client.get("/metrics/dashboard?workspace_id=other", headers=headers).status_code == 403
        response = client.get("/metrics/dashboard", headers=headers)
        assert response.status_code == 200
        assert values(response.json())["total_sales"] == 10
        assert client.get("/metrics/status", headers=headers).json()["sources"][0]["state"] == "failed"


def test_separate_net_amount_and_confirmed_ingestion_currency(db):
    dataset = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,net_revenue,cost\n1,2024-01-01,100,80,30\n2,2024-01-02,200,170,60\n")
    save_settings("default", DashboardSettings(dataset_id=dataset["id"], legacy_currency="toman", cost_mode="cogs_total"))
    report = dashboard("default")
    assert values(report)["total_sales"] == 3000
    assert values(report)["net_revenue"] == 2500
    assert values(report)["gross_profit"] == 1600
    from app.services import sync_service as sync
    preview = sync.preview_file("mapped", "sales.csv", "شماره فاکتور,تاریخ,مبلغ\n001,1403/01/01,100\n".encode(), None, None, None)
    sync.commit_preview("mapped", preview["session_id"], {"name": "mapped", "strategy": "incremental", "keys": ["شماره_فاکتور"], "options": {"roles": {"شماره_فاکتور": "invoice_id", "تاریخ": "transaction_date", "مبلغ": "revenue"}, "currency": "toman"}})
    save_settings("mapped", DashboardSettings(legacy_currency="toman", display_currency="rial"))
    mapped = dashboard("mapped")
    assert values(mapped)["total_sales"] == 1000  # ingestion already stored rials
    assert next(item for item in mapped["metrics"] if item["id"] == "total_sales")["unit"] == "rial"


def test_jalali_calendar_month_uses_equivalent_elapsed_days(db):
    ingest_dataset("orders.csv", b"order_id,order_date,order_amount\n1,2024-02-20,20\n2,2024-02-25,30\n3,2024-03-20,40\n4,2024-03-25,60\n")
    report = dashboard("default", "1403/01/01", "1403/01/31", "jalali", today=date(2024, 3, 25))
    p = report["period"]
    assert p["incomplete"] and p["previous_start_jalali"] == "1402/12/01" and p["previous_end_jalali"] == "1402/12/06"
    assert p["comparison_available"]
    sales = next(item for item in report["metrics"] if item["id"] == "total_sales")
    assert sales["value"] == 100 and sales["previous"] == 50 and sales["change_percent"] == 100
    assert dashboard("default", today=date(2024, 3, 25), preset="month")["period"]["previous_start_jalali"] == "1402/12/01"


def test_unconfirmed_amount_and_missing_invoice_are_not_guessed(db):
    ingest_dataset("expenses.csv", b"date,amount\n2024-01-01,50\n")
    assert values(dashboard("default"))["total_sales"] is None
    data = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,cost\n1,2024-01-01,100,10\n,2024-01-02,200,20\n")
    save_settings("default", DashboardSettings(dataset_id=data["id"], amount_grain="invoice", cost_mode="recorded"))
    result = values(dashboard("default"))
    assert result["total_sales"] is None and result["total_cost"] is None and result["order_count"] is None


def test_persian_legacy_net_revenue_is_distinct_from_gross(db):
    data = ingest_dataset("فروش.csv", "شماره فاکتور,تاریخ فروش,درآمد خالص\n۱,2024-01-01,100\n۲,2024-01-02,200\n".encode())
    save_settings("default", DashboardSettings(dataset_id=data["id"], legacy_currency="rial"))
    result = values(dashboard("default"))
    assert result["net_revenue"] == 300 and result["total_sales"] is None and result["order_count"] == 2


def test_agent_metrics_tool_uses_same_deterministic_evidence(db):
    from app.agent.orchestrator import AnalyticsReActAgent, AgentSessionState
    ingest_dataset("orders.csv", b"order_id,order_date,order_amount\n1,2024-01-01,10\n2,2024-01-02,20\n")
    save_settings("default", DashboardSettings(legacy_currency="rial", display_currency="toman"))
    agent = AnalyticsReActAgent(gemini_service=object())
    state = AgentSessionState(workspace_id="default")
    result = agent._execute_tool("get_business_metrics", {"metric_id": "total_sales", "start": "2024-01-01", "end": "2024-01-02"}, state)
    assert result["rows"][0]["total_sales"] == 30
    assert result["rows"][0]["total_sales_toman"] == 3
    assert state.sql_results[-1] is result
    series = agent._execute_tool("get_business_metrics", {"metric_id": "total_sales", "start": "2024-01-01", "end": "2024-01-02", "include_series": True}, state)
    assert [row["total_sales"] for row in series["rows"]] == [10, 20]
    assert [row["total_sales_toman"] for row in series["rows"]] == [1, 2]
    chart = agent._execute_tool("create_chart", {"chart_type": "line", "title": "Sales", "x_column": "date", "y_columns": ["total_sales"]}, state)
    assert chart["status"] == "success" and chart["chart_config"]["data"]["datasets"][0]["data"] == [10, 20]


def test_completed_purchase_metrics_exclude_refunded_and_cancelled_orders(db):
    dataset = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,status,customer_id,product_id,quantity\n"
                             b"1,2024-01-01,100,cancelled,A,P,2\n"
                             b"2,2024-03-01,200,completed,B,Q,1\n"
                             b"3,2024-03-02,300,refunded,C,Q,2\n")
    save_settings("default", DashboardSettings(dataset_id=dataset["id"], net_mode="completed", legacy_currency="toman"))
    result = values(dashboard("default", "2024-03-01", "2024-03-02"))
    assert result["total_sales"] == 5000 and result["net_revenue"] == 2000
    assert result["order_count"] == 2 and result["products_sold"] == 1
    assert result["unique_customers"] == 1 and result["new_customers"] == 1


def test_comparison_retains_products_without_current_observations(db):
    ingest_dataset("sales.csv", b"order_id,order_date,order_amount,product_id,quantity\n"
                   b"1,2024-03-01,100,P,1\n2,2024-03-02,200,P,1\n3,2024-03-03,300,P,1\n"
                   b"4,2024-03-04,100,Q,1\n5,2024-03-05,100,Q,1\n6,2024-03-06,100,Q,1\n")
    report = dashboard("default", "2024-03-04", "2024-03-06")
    prior_only = next(row for row in report["breakdowns"]["product"]["rows"] if row["identifier"] == "P")
    assert prior_only["observed_current"] is False
    assert prior_only["values"]["total_sales"] is None and prior_only["previous"]["total_sales"] == 600
    assert any(item["kind"] == "product_no_activity" and item["label"] == "P" for item in report["insights"])


def test_scoped_bilingual_answer_and_chart_use_exact_dashboard_data(db):
    from app.agent.orchestrator import AnalyticsReActAgent, AgentSessionState
    from app.models import DashboardContext
    dataset = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,product_id\n1,2024-03-01,100,P\n2,2024-03-02,200,P\n3,2024-03-03,900,Q\n")
    save_settings("default", DashboardSettings(dataset_id=dataset["id"], legacy_currency="toman", display_currency="toman"))
    context = DashboardContext(start="2024-03-01", end="2024-03-03", dimension="product", value=filter_token("default", "product", "P"), metric_id="total_sales")
    agent = AnalyticsReActAgent(gemini_service=object())
    english = agent.run("What are the recorded sales in this dashboard selection?", "default", context)
    persian = agent.run("نمودار روزانه فروش ثبت‌شده را در فیلتر فعلی داشبورد نشان بده.", "default", context)
    assert "300 Toman" in english.answer and english.verification["grounded"]
    assert "۳۰۰ تومان" in persian.answer and persian.verification["grounded"]
    assert persian.chart["data"]["datasets"][0]["data"] == [100, 200, None]
    selected = agent.run("این شاخص چقدر است؟", "default", context)
    assert "۳۰۰ تومان" in selected.answer and selected.verification["grounded"]
    state = AgentSessionState(workspace_id="default", dashboard_context=context)
    assert agent._execute_tool("query_database", {"sql": "SELECT SUM(order_amount) FROM sales"}, state)["status"] == "error"


def test_historical_insight_and_partial_quality_status(db):
    records = ["order_id,order_date,order_amount"]
    for day in range(1, 13):
        records.append(f"{day},2024-01-{day:02d},{10 if day <= 6 else 30}")
    ingest_dataset("orders.csv", ("\n".join(records) + "\n").encode())
    report = dashboard("default", "2024-01-10", "2024-01-12", today=date(2024, 1, 12))
    assert any(item["kind"] == "historical_change" and item["percent"] == 200 for item in report["insights"])
    conn = get_connection()
    try:
        conn.execute("UPDATE _meta_sync_runs SET rejected=2 WHERE workspace_id='default'")
        conn.execute("UPDATE _meta_data_sources SET last_error='بعضی سطرها نیازمند بررسی هستند' WHERE workspace_id='default'")
        conn.commit()
        assert source_status(conn, "default")["sources"][0]["state"] == "quality"
    finally:
        conn.close()


def test_dashboard_reads_latest_successful_incremental_source(db):
    from app.services import sync_service as sync
    options = {"roles": {"order_id": "invoice_id", "order_date": "transaction_date", "amount": "revenue"}, "currency": "rial", "required": ["amount"]}
    request = {"name": "currency", "strategy": "incremental", "keys": ["order_id"], "options": options}
    first = sync.preview_file("default", "orders.csv", b"order_id,order_date,amount\n001,2024-01-01,100\n", None, None, None)
    source_id = sync.commit_preview("default", first["session_id"], request)["source_id"]
    initial = dashboard("default")
    assert values(initial)["total_sales"] == 100
    second = sync.preview_file("default", "orders.csv", b"order_id,order_date,amount\n001,2024-01-01,150\n", None, None, source_id)
    sync.commit_preview("default", second["session_id"], request)
    updated = dashboard("default")
    assert values(updated)["total_sales"] == 150
    assert updated["status"]["sources"][0]["revision"] > initial["status"]["sources"][0]["revision"]
    bad = sync.preview_file("default", "orders.csv", b"order_id,order_date,amount\n001,2024-01-01,invalid\n", None, None, source_id)
    with pytest.raises(sync.SourceError):
        sync.commit_preview("default", bad["session_id"], request)
    failed = dashboard("default")
    assert values(failed)["total_sales"] == 150 and failed["status"]["sources"][0]["state"] == "failed"


def test_refunds_negative_comparison_sparse_window_and_tehran_day(db):
    from app.services.semantic_layer import as_date
    assert as_date("2024-03-19T21:00:00+00:00") == date(2024, 3, 20)
    data = ingest_dataset("sales.csv", b"order_id,order_date,order_amount,status,cogs\n1,2024-01-01,-20,refunded,0\n2,2024-01-02,100,completed,40\n3,2024-01-04,25,cancelled,0\n")
    save_settings("default", DashboardSettings(dataset_id=data["id"], net_mode="completed", cost_mode="cogs_total", legacy_currency="rial"))
    report = dashboard("default", "2024-01-02", "2024-01-02")
    sales = next(item for item in report["metrics"] if item["id"] == "total_sales")
    assert sales["previous"] == -20 and sales["change"] == 120 and sales["change_percent"] is None
    assert values(dashboard("default", "2024-01-01", "2024-01-01"))["net_revenue"] == 0
    sparse = dashboard("default", "2024-01-03", "2024-01-03")
    assert values(sparse)["total_sales"] is None and sparse["series"]["points"][0]["values"]["total_sales"] is None
