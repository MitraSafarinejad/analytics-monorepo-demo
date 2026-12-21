from types import SimpleNamespace
import pytest
from google.genai import types

from app.agent.orchestrator import AnalyticsReActAgent, _compact_tool_output_for_llm
from app.config import settings
from app.database import init_db
from app.services.ingestion_service import ingest_dataset, ingest_knowledge_document


class FakeGeminiService:
    """Simulates a multi-step ReAct trajectory including SQL self-correction."""

    def __init__(self, scripted_turns):
        self._turns = list(scripted_turns)
        self.call_count = 0

    def generate(self, contents, system_instruction, tools=None, temperature=0.15, disable_tool_calls=False, timeout_seconds=None):
        turn = self._turns[self.call_count]
        self.call_count += 1
        return turn

    @staticmethod
    def extract_usage(response):
        meta = getattr(response, "usage_metadata", None)
        if meta is None:
            return None
        return {
            "prompt_tokens": meta.prompt_token_count,
            "candidates_tokens": meta.candidates_token_count,
            "total_tokens": meta.total_token_count,
        }


def _make_fc_response(name: str, args: dict, prompt_t: int = 100, cand_t: int = 30):
    fc = SimpleNamespace(name=name, args=args)
    part = types.Part.from_function_call(name=name, args=args)
    content = types.Content(role="model", parts=[part])
    return SimpleNamespace(
        function_calls=[fc],
        candidates=[SimpleNamespace(content=content)],
        text="",
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt_t,
            candidates_token_count=cand_t,
            total_token_count=prompt_t + cand_t,
        ),
    )


def _make_text_response(text: str, with_usage: bool = True):
    usage = (
        SimpleNamespace(prompt_token_count=150, candidates_token_count=60, total_token_count=210)
        if with_usage
        else None
    )
    return SimpleNamespace(
        function_calls=[],
        candidates=[SimpleNamespace(content=types.Content(role="model", parts=[types.Part.from_text(text=text)]))],
        text=text,
        usage_metadata=usage,
    )


@pytest.fixture()
def agent_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "agent_test.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    init_db()

    sales_csv = (
        b"order_date,region,revenue,status\n"
        b"2026-07-05,North,1000,completed\n"
        b"2026-08-12,North,1500,completed\n"
        b"2026-08-20,South,500,refunded\n"
        b"2026-09-14,North,2100,completed\n"
    )
    kb_md = b"# KPI Rules\nNet Revenue only counts orders where status = 'completed'.\n"

    ingest_dataset("sales.csv", sales_csv, workspace_id="default")
    ingest_knowledge_document("kpi_rules.md", kb_md, workspace_id="default")
    return tmp_path


def test_react_loop_with_self_correction_and_chart(agent_workspace):
    scripted = [
        _make_fc_response("search_knowledge_base", {"query": "Net Revenue"}),
        _make_fc_response("get_database_schema", {"include_sample_rows": True}),
        # Deliberately wrong column name first -> triggers SQLite error & self-correction
        _make_fc_response(
            "query_database",
            {"sql": "SELECT strftime('%Y-%m', order_date) AS month, SUM(amount) AS net_revenue FROM sales GROUP BY month"},
        ),
        # Corrected SQL using KB rule (status = 'completed') and real column `revenue`
        _make_fc_response(
            "query_database",
            {
                "sql": (
                    "SELECT strftime('%Y-%m', order_date) AS month, ROUND(SUM(revenue), 2) AS net_revenue "
                    "FROM sales WHERE status = 'completed' GROUP BY month ORDER BY month ASC"
                )
            },
        ),
        _make_fc_response(
            "create_chart",
            {
                "chart_type": "line",
                "title": "Monthly Net Revenue",
                "x_column": "month",
                "y_columns": ["net_revenue"],
            },
        ),
        _make_fc_response(
            "verify_answer",
            {"draft_answer": "Monthly Net Revenue grew from 1,000 in 2026-07 to 1,500 in 2026-08 and 2,100 in 2026-09 (total 4,600)."},
        ),
        _make_text_response(
            "Net Revenue (excluding refunded orders per kpi_rules.md) grew steadily: 1,000 in 2026-07, 1,500 in 2026-08, and 2,100 in 2026-09 (total 4,600)."
        ),
    ]

    agent = AnalyticsReActAgent(gemini_service=FakeGeminiService(scripted), max_iterations=7)
    res = agent.run("Show monthly net revenue and explain the trend.")

    assert res.sql is not None
    assert "status = 'completed'" in res.sql
    assert res.table is not None
    assert res.table.row_count == 3
    assert res.chart is not None
    assert res.chart["type"] == "line"
    assert res.chart["data"]["labels"] == ["2026-07", "2026-08", "2026-09"]

    # Trace captures the failed SQL step AND the corrected SQL step
    assert len(res.trace) == 7
    assert res.trace[-1].tool_name == "verify_answer (auto)"
    assert res.trace[2].tool_name == "query_database"
    assert res.trace[2].status == "error"
    assert res.trace[3].tool_name == "query_database"
    assert res.trace[3].status == "success"

    assert res.verification is not None
    assert res.verification["grounded"] is True
    assert res.token_usage is not None
    assert res.token_usage.total_tokens == (6 * 130) + 210


def test_final_answer_is_rechecked_after_draft_verification(agent_workspace):
    scripted = [
        _make_fc_response("search_knowledge_base", {"query": "Net Revenue"}),
        _make_fc_response("query_database", {"sql": "SELECT SUM(revenue) AS net_revenue FROM sales WHERE status = 'completed'"}),
        _make_fc_response("verify_answer", {"draft_answer": "Net Revenue is 4600."}),
        _make_text_response("Net Revenue is 90000."),
    ]
    service = FakeGeminiService(scripted)
    res = AnalyticsReActAgent(gemini_service=service).run("Total net revenue?")
    assert res.verification["grounded"] is False
    assert res.trace[-1].tool_name == "verify_answer (auto)"
    assert service.call_count == 4


def test_answer_without_tools_cannot_be_verified(agent_workspace):
    res = AnalyticsReActAgent(gemini_service=FakeGeminiService([
        _make_text_response("Total revenue is 90000.")
    ])).run("Total revenue?")
    assert res.verification["grounded"] is False
    assert res.trace[-1].tool_name == "verify_answer (auto)"


def test_tool_budget_and_invalid_arguments(agent_workspace, monkeypatch):
    monkeypatch.setattr(settings, "max_agent_tool_calls", 2)
    service = FakeGeminiService([
        _make_fc_response("search_knowledge_base", {"query": "revenue", "top_k": "invalid"}),
        _make_fc_response("query_database", {"sql": "SELECT SUM(revenue) AS total_revenue FROM sales"}),
        _make_text_response("Total revenue is 5100."),
    ])
    result = AnalyticsReActAgent(gemini_service=service).run("Revenue?")
    assert result.trace[0].status == "error"
    assert result.trace[1].status == "success"
    assert result.table.rows == [{"total_revenue": 5100}]
    assert service.call_count == 3


def test_new_sql_invalidates_previous_chart(agent_workspace):
    service = FakeGeminiService([
        _make_fc_response("query_database", {"sql": "SELECT order_date, revenue FROM sales"}),
        _make_fc_response("create_chart", {"chart_type": "line", "title": "Sales", "x_column": "order_date", "y_columns": ["revenue"]}),
        _make_fc_response("query_database", {"sql": "SELECT SUM(revenue) AS total_revenue FROM sales"}),
        _make_text_response("Total revenue is 5100."),
    ])
    result = AnalyticsReActAgent(gemini_service=service).run("Total?")
    assert result.chart is None
    assert result.table.rows == [{"total_revenue": 5100}]


def test_tool_context_budget(monkeypatch):
    result = {"status": "success", "columns": ["description"], "rows": [{"description": "x" * 2000}], "row_count": 1}
    compact = _compact_tool_output_for_llm("query_database", result)
    assert compact["rows"][0]["description"].endswith("[truncated]")
    assert len(result["rows"][0]["description"]) == 2000
    monkeypatch.setattr(settings, "max_tool_context_chars", 100)
    assert _compact_tool_output_for_llm("query_database", result)["status"] == "error"
