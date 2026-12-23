import time
import logging
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from google.genai import types

from app.agent.prompts import build_system_prompt
from app.config import settings
from app.database import normalize_workspace_id
from app.models import ChatResponse, QueryTable, TokenUsage, TraceStep
from app.services.gemini_service import GeminiConfigError, GeminiService
from app.services.ingestion_service import list_datasets, list_kb_documents
from app.services.metrics_engine import METRICS, dashboard, json_number
from app.tools.chart_tool import build_chart_config
from app.tools.knowledge_tool import search_knowledge_base
from app.tools.query_tool import execute_sql_query
from app.tools.schema_tool import get_database_schema
from app.tools.verification_tool import verify_grounded_answer

logger = logging.getLogger(__name__)


def _build_tool_declarations() -> list[types.Tool]:
    declarations = [
        types.FunctionDeclaration(
            name="search_knowledge_base",
            description=(
                "Search uploaded business documents (PDF, Markdown, TXT) using BM25 keyword ranking "
                "to retrieve official KPI definitions, metric formulas, exclusions, and business rules."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(
                        type=types.Type.STRING,
                        description="Focused search keywords or business metric name to look up.",
                    ),
                    "top_k": types.Schema(
                        type=types.Type.INTEGER,
                        description="Maximum number of passages to return (default 4, max 8).",
                    ),
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_database_schema",
            description=(
                "Inspect all uploaded dataset tables in the active workspace, including column names, "
                "SQLite types, semantic types (date/numeric/categorical), min/max ranges, sample values, "
                "sample rows, and detected join keys."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "include_sample_rows": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Whether to include 3 sample rows per table (default true).",
                    ),
                    "table_names": types.Schema(type=types.Type.ARRAY, items=types.Schema(type=types.Type.STRING),
                                                description="Optional subset of exact workspace table names to inspect."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_business_metrics",
            description="Read the same deterministic, validated business metrics used by the dashboard. Use it for standard KPIs and period comparisons. Returns values, confirmed units and availability. An unavailable metric must not be reconstructed by guessing its definition.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "metric_id": types.Schema(type=types.Type.STRING, description="A metric ID, e.g. total_sales, net_revenue, order_count, gross_profit, gross_margin, net_profit, unique_customers, new_customers, returning_customers, products_sold, average_order_value, total_cost, purchase_frequency. Omit for all summaries."),
                    "start": types.Schema(type=types.Type.STRING, description="Inclusive ISO or Jalali year/month/day start; omit both dates for the dashboard's default period."),
                    "end": types.Schema(type=types.Type.STRING, description="Inclusive reporting end."),
                    "calendar": types.Schema(type=types.Type.STRING, description="gregorian or jalali (default gregorian)."),
                    "include_series": types.Schema(type=types.Type.BOOLEAN, description="Return the exact period time series for one metric ID instead of a summary."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="query_database",
            description=(
                "Validate (via SQLGlot) and safely execute a single read-only SQLite SELECT query "
                "against uploaded tables in the active workspace. Returns columns, rows, and exact "
                "numeric_summary aggregates."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "sql": types.Schema(
                        type=types.Type.STRING,
                        description="A single valid SQLite SELECT (or WITH ... SELECT) query.",
                    ),
                    "purpose": types.Schema(
                        type=types.Type.STRING,
                        description="Short description of what this query computes.",
                    ),
                },
                required=["sql"],
            ),
        ),
        types.FunctionDeclaration(
            name="create_chart",
            description=(
                "Generate a Chart.js v4 visualization config directly from the most recent successful "
                "query_database or get_business_metrics result. Never pass raw data arrays; specify only column names and chart type."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "chart_type": types.Schema(
                        type=types.Type.STRING,
                        description=(
                            "Chart type: line, bar, horizontal_bar, grouped_bar, stacked_bar, "
                            "doughnut, pie, or scatter."
                        ),
                    ),
                    "title": types.Schema(
                        type=types.Type.STRING,
                        description="Clear descriptive chart title.",
                    ),
                    "x_column": types.Schema(
                        type=types.Type.STRING,
                        description="Exact column name from the latest analytical result for the X-axis or labels.",
                    ),
                    "y_columns": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.STRING),
                        description="One or more exact numeric column names from the latest analytical result.",
                    ),
                    "series_column": types.Schema(
                        type=types.Type.STRING,
                        description=(
                            "Optional categorical column to pivot into multiple series "
                            "(e.g., region or product_category for multi-line or grouped/stacked bars)."
                        ),
                    ),
                    "x_axis_label": types.Schema(
                        type=types.Type.STRING,
                        description="Optional clean display label for the X axis.",
                    ),
                    "y_axis_label": types.Schema(
                        type=types.Type.STRING,
                        description="Optional clean display label for the Y axis.",
                    ),
                },
                required=["chart_type", "title", "x_column", "y_columns"],
            ),
        ),
        types.FunctionDeclaration(
            name="verify_answer",
            description=(
                "Verify that a draft analytical summary is grounded in the executed SQL results "
                "and retrieved Knowledge Base context before returning the final response."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "draft_answer": types.Schema(
                        type=types.Type.STRING,
                        description="Draft summary containing key numbers and claims to verify.",
                    ),
                },
                required=["draft_answer"],
            ),
        ),
    ]
    return [types.Tool(function_declarations=declarations)]


@dataclass
class AgentSessionState:
    workspace_id: str
    deadline: float | None = None
    has_kb_documents: bool = False
    sql_results: list[dict[str, Any]] = field(default_factory=list)
    latest_success_sql: dict[str, Any] | None = None
    kb_passages: list[dict[str, Any]] = field(default_factory=list)
    knowledge_cache: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)
    schema_cache: dict[tuple[bool, tuple[str, ...] | None], dict[str, Any]] = field(default_factory=dict)
    chart_config: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    trace: list[TraceStep] = field(default_factory=list)


def _sanitize_args(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k, v in (args or {}).items():
        if any(secret in k.lower() for secret in ("key", "token", "secret", "password")):
            clean[k] = "***"
        elif isinstance(v, str) and len(v) > 260:
            clean[k] = v[:260] + "..."
        else:
            clean[k] = v
    return clean


def _compact_tool_output_for_llm(tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
    """Keep tool output rich for reasoning without blowing up prompt tokens."""
    payload = result
    def compact_row(row: dict[str, Any]) -> dict[str, Any]:
        return {key: value[:512] + " [truncated]" if isinstance(value, str) and len(value) > 512 else value
                for key, value in row.items()}

    if tool_name == "query_database" and result.get("status") == "success":
        rows = result.get("rows", [])
        payload = {
            "status": "success",
            "sql": result.get("sql"),
            "columns": result.get("columns", []),
            "row_count": result.get("row_count", 0),
            "truncated": result.get("truncated", False),
            "result_limited": result.get("result_limited", False),
            "rows": [compact_row(row) for row in rows[:40]],
            "rows_omitted_for_context": max(0, len(rows) - 40),
            "numeric_summary": result.get("numeric_summary", {}),
        }
    elif tool_name == "get_database_schema" and result.get("status") == "success":
        payload = {**result, "tables": [{**table, "sample_rows": [compact_row(row) for row in table.get("sample_rows", [])]}
                                        for table in result.get("tables", [])]}
    elif tool_name == "create_chart" and result.get("status") == "success":
        payload = {
            "status": "success",
            "chart_type": result.get("chart_type"),
            "series_count": result.get("series_count"),
            "point_count": result.get("point_count"),
            "message": "Chart configuration successfully generated and attached to the response.",
        }
    if len(json.dumps(payload, ensure_ascii=False)) > settings.max_tool_context_chars:
        return {"status": "error", "error": "Tool output exceeds the context budget. Request fewer tables or columns, or a narrower SQL query."}
    return payload


def _summarize_observation(tool_name: str, result: dict[str, Any]) -> str:
    status = result.get("status", "unknown")
    if status == "error":
        return f"Error: {str(result.get('error', 'Unknown error'))[:180]}"

    if tool_name == "search_knowledge_base":
        count = result.get("match_count", 0)
        if count == 0:
            return result.get("message", "No matching KB passages found.")
        sources = sorted({p["filename"] for p in result.get("passages", [])})
        return f"Retrieved {count} passage(s) from {', '.join(sources)}."

    if tool_name == "get_database_schema":
        tables = [t["table_name"] for t in result.get("tables", [])]
        if not tables:
            return "No datasets available in workspace."
        return f"Inspected {len(tables)} table(s): {', '.join(tables)}."

    if tool_name == "query_database":
        cols = result.get("columns", [])
        return f"Returned {result.get('row_count', 0)} row(s) with columns [{', '.join(cols[:6])}]."

    if tool_name == "create_chart":
        return (
            f"Built '{result.get('chart_type')}' chart "
            f"({result.get('series_count', 1)} series, {result.get('point_count', 0)} points)."
        )

    if tool_name == "verify_answer":
        warnings = result.get("warnings", [])
        if not warnings:
            return "Verified: numeric and date checks passed against available evidence."
        return f"Needs review ({len(warnings)} warning): {warnings[0][:140]}"

    return f"Completed with status: {status}"


def _extract_function_calls(response: Any) -> list[Any]:
    calls = getattr(response, "function_calls", None)
    if calls:
        return list(calls)

    extracted: list[Any] = []
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            fc = getattr(part, "function_call", None)
            if fc is not None:
                extracted.append(fc)
    return extracted


def _extract_text(response: Any) -> str:
    chunks: list[str] = []
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            # Skip internal thinking parts if exposed by Gemini 2.5+
            if getattr(part, "thought", False):
                continue
            txt = getattr(part, "text", None)
            if txt:
                chunks.append(txt)
    return "\n".join(chunks).strip()


class AnalyticsReActAgent:
    def __init__(
        self,
        gemini_service: GeminiService | None = None,
        max_iterations: int | None = None,
    ):
        self.gemini = gemini_service or GeminiService()
        self.max_iterations = max_iterations or settings.max_agent_iterations
        self.tools = _build_tool_declarations()

    def _execute_tool(
        self,
        tool_name: str,
        raw_args: dict[str, Any],
        state: AgentSessionState,
    ) -> dict[str, Any]:
        args = dict(raw_args or {})

        if tool_name == "search_knowledge_base":
            top_k = min(max(int(args.get("top_k", 4)), 1), 8)
            query = str(args.get("query", "")).strip()
            if not query:
                return {"status": "error", "error": "Search query is required."}
            key = (query.casefold(), top_k)
            if key not in state.knowledge_cache:
                state.knowledge_cache[key] = search_knowledge_base(query=query, workspace_id=state.workspace_id, top_k=top_k)
            result = state.knowledge_cache[key]
            if result.get("passages"):
                known = {p["chunk_id"] for p in state.kb_passages}
                state.kb_passages.extend(p for p in result["passages"] if p["chunk_id"] not in known)
            return result

        if tool_name == "get_database_schema":
            include_samples = args.get("include_sample_rows", True)
            if not isinstance(include_samples, bool):
                return {"status": "error", "error": "include_sample_rows must be boolean."}
            table_names = args.get("table_names")
            if table_names is not None and (not isinstance(table_names, list) or not all(isinstance(name, str) for name in table_names)):
                return {"status": "error", "error": "table_names must be an array of strings."}
            key = (include_samples, tuple(table_names) if table_names is not None else None)
            if key not in state.schema_cache:
                state.schema_cache[key] = get_database_schema(workspace_id=state.workspace_id, include_sample_rows=include_samples, table_names=table_names)
            return state.schema_cache[key]

        if tool_name == "query_database":
            result = execute_sql_query(
                sql=str(args.get("sql", "")),
                workspace_id=state.workspace_id,
                timeout_seconds=max(0.001, state.deadline - time.perf_counter()) if state.deadline else None,
            )
            state.sql_results.append(result)
            if result.get("status") == "success":
                state.latest_success_sql = result
                state.chart_config = None
            return result

        if tool_name == "get_business_metrics":
            metric_id = args.get("metric_id")
            include_series = args.get("include_series", False)
            if metric_id is not None and metric_id not in METRICS or not isinstance(include_series, bool) or include_series and not metric_id:
                return {"status": "error", "error": "Choose a valid metric ID for a time series."}
            report = dashboard(state.workspace_id, args.get("start"), args.get("end"), args.get("calendar", "gregorian"), include_details=include_series)
            metrics = [item for item in report["metrics"] if metric_id is None or item["id"] == metric_id]
            period = report["period"]
            display_toman = {item["id"] for item in metrics if item["unit"] == "rial" and report["config"]["display_currency"] == "toman"}
            for item in metrics:
                item["display_unit"] = "toman" if item["id"] in display_toman else item["unit"]
                if item["id"] in display_toman:
                    for field_name in ("value", "previous", "change"):
                        item[f"display_{field_name}"] = json_number(Decimal(str(item[field_name])) / 10) if item[field_name] is not None else None
            if include_series:
                rows = [{"date": point["date"], "jalali_date": point["label"], metric_id: point["values"][metric_id], f"previous_{metric_id}": point["previous"][metric_id]} for point in report["series"]["points"]]
            else:
                record = {"period_start": period["start"], "period_end": period["end"], "jalali_start": period["start_jalali"], "jalali_end": period["end_jalali"]}
                for item in metrics:
                    record[item["id"]] = item["value"]
                    record[f"previous_{item['id']}"] = item["previous"]
                    record[f"change_percent_{item['id']}"] = item["change_percent"]
                rows = [record]
            for row in rows:
                for key in display_toman:
                    for column in (key, f"previous_{key}"):
                        value = row.get(column)
                        row[f"{column}_toman"] = json_number(Decimal(str(value)) / 10) if value is not None else None
            result = {"status": "success", "source": "deterministic_metrics_engine", "columns": list(rows[0]) if rows else [], "rows": rows, "row_count": len(rows), "truncated": False, "result_limited": False, "numeric_summary": {}, "metrics": metrics, "period": period, "warnings": report["warnings"]}
            state.sql_results.append(result)
            state.latest_success_sql = result
            state.chart_config = None
            return result

        if tool_name == "create_chart":
            if not state.latest_success_sql:
                return {
                    "status": "error",
                    "error": "No successful analytical result is available yet. Run query_database or get_business_metrics first.",
                }
            y_cols = args.get("y_columns") or []
            if isinstance(y_cols, str):
                y_cols = [y_cols]
            if not isinstance(y_cols, list) or not all(isinstance(c, str) for c in y_cols):
                return {"status": "error", "error": "y_columns must be a list of column names."}
            result = build_chart_config(
                rows=state.latest_success_sql.get("rows", []),
                chart_type=str(args.get("chart_type", "bar")),
                title=str(args.get("title", "Analysis Chart")),
                x_column=str(args.get("x_column", "")),
                y_columns=[str(c) for c in y_cols],
                series_column=str(args["series_column"]) if args.get("series_column") else None,
                x_axis_label=str(args["x_axis_label"]) if args.get("x_axis_label") else None,
                y_axis_label=str(args["y_axis_label"]) if args.get("y_axis_label") else None,
            )
            if result.get("status") == "success":
                state.chart_config = result["chart_config"]
            return result

        if tool_name == "verify_answer":
            result = verify_grounded_answer(
                draft_answer=str(args.get("draft_answer", "")),
                sql_results=state.sql_results,
                kb_passages=state.kb_passages,
                has_kb_documents=state.has_kb_documents,
            )
            return result

        return {"status": "error", "error": f"Unknown tool: '{tool_name}'."}

    def run(self, question: str, workspace_id: str | None = None) -> ChatResponse:
        start_time = time.perf_counter()
        deadline = start_time + settings.agent_timeout_seconds
        ws = normalize_workspace_id(workspace_id)

        datasets = list_datasets(ws)
        kb_docs = list_kb_documents(ws)

        state = AgentSessionState(
            workspace_id=ws,
            deadline=deadline,
            has_kb_documents=len(kb_docs) > 0,
        )

        system_prompt = build_system_prompt(
            workspace_id=ws,
            dataset_names=[d["table_name"] for d in datasets],
            kb_doc_names=[d["filename"] for d in kb_docs],
        )

        contents: list[Any] = [
            types.Content(role="user", parts=[types.Part.from_text(text=question)])
        ]

        usage_totals = {"prompt_tokens": 0, "candidates_tokens": 0, "total_tokens": 0}
        has_usage = False
        final_answer = ""
        answer_failed = False
        step_counter = 0

        try:
            for iteration in range(1, self.max_iterations + 1):
                if time.perf_counter() >= deadline:
                    break
                response = self.gemini.generate(
                    contents=contents,
                    system_instruction=system_prompt,
                    tools=self.tools,
                    timeout_seconds=max(0.001, deadline - time.perf_counter()),
                )

                usage = self.gemini.extract_usage(response)
                if usage:
                    has_usage = True
                    usage_totals["prompt_tokens"] += usage["prompt_tokens"]
                    usage_totals["candidates_tokens"] += usage["candidates_tokens"]
                    usage_totals["total_tokens"] += usage["total_tokens"]

                function_calls = _extract_function_calls(response)

                if not function_calls:
                    final_answer = _extract_text(response)
                    break

                # Append the exact model Content object (preserves thought signatures in Gemini 2.5+)
                candidates = getattr(response, "candidates", None) or []
                if candidates and getattr(candidates[0], "content", None):
                    contents.append(candidates[0].content)

                tool_response_parts: list[types.Part] = []
                for fc in function_calls:
                    if step_counter >= settings.max_agent_tool_calls or time.perf_counter() >= deadline:
                        tool_response_parts.append(types.Part.from_function_response(name=fc.name, response={"status": "error", "error": "Agent tool or time budget exhausted."}))
                        continue
                    step_counter += 1
                    tool_name = fc.name
                    raw_args: dict[str, Any] = {}

                    t0 = time.perf_counter()
                    try:
                        raw_args = dict(fc.args) if getattr(fc, "args", None) else {}
                        tool_result = self._execute_tool(tool_name, raw_args, state)
                    except (TypeError, ValueError):
                        tool_result = {"status": "error", "error": "Invalid tool arguments. Check the tool schema and retry."}
                    except Exception as exc:
                        logger.error("Agent tool failed", extra={"tool_name": tool_name, "error_type": type(exc).__name__})
                        tool_result = {"status": "error", "error": "Tool execution failed. Check the available data and retry."}
                    duration_ms = round((time.perf_counter() - t0) * 1000, 2)

                    compact_payload = _compact_tool_output_for_llm(tool_name, tool_result)
                    status = "error" if compact_payload.get("status") == "error" else "success"
                    state.trace.append(
                        TraceStep(
                            step=step_counter,
                            tool_name=tool_name,
                            arguments=_sanitize_args(tool_name, raw_args),
                            status=status,
                            observation_summary=_summarize_observation(tool_name, compact_payload if status == "error" else tool_result),
                            duration_ms=duration_ms,
                        )
                    )

                    tool_response_parts.append(
                        types.Part.from_function_response(
                            name=tool_name,
                            response=compact_payload,
                        )
                    )

                contents.append(types.Content(role="user", parts=tool_response_parts))
                if step_counter >= settings.max_agent_tool_calls:
                    break

            # If loop hit max_iterations while still calling tools, force one final plain-text synthesis pass
            if not final_answer and time.perf_counter() < deadline:
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(
                                text=(
                                    "You have reached the maximum tool steps. "
                                    "Write your final, grounded analytical answer in plain text now using ONLY the gathered tool results."
                                )
                            )
                        ],
                    )
                )
                synth_response = self.gemini.generate(
                    contents=contents,
                    system_instruction=system_prompt,
                    tools=self.tools,
                    disable_tool_calls=True,
                    timeout_seconds=max(0.001, deadline - time.perf_counter()),
                )
                usage = self.gemini.extract_usage(synth_response)
                if usage:
                    has_usage = True
                    usage_totals["prompt_tokens"] += usage["prompt_tokens"]
                    usage_totals["candidates_tokens"] += usage["candidates_tokens"]
                    usage_totals["total_tokens"] += usage["total_tokens"]
                final_answer = _extract_text(synth_response)

        except GeminiConfigError as exc:
            answer_failed = True
            final_answer = f"Configuration error: {exc}"
        except Exception as exc:
            answer_failed = True
            logger.error("Analytics agent failed", extra={"error_type": type(exc).__name__})
            final_answer = "The analytics agent encountered an error while processing the request. Please try again."

        if not final_answer:
            answer_failed = True
            final_answer = (
                "I could not produce a final answer from the available data. "
                "Please check your uploaded datasets or try rephrasing the question."
            )

        # Automatic deterministic grounding check (0 extra LLM calls)
        # Any tool-level check applies to its draft only. Always check the final
        # text, including responses without SQL or retrieved evidence.
        t_ver = time.perf_counter()
        state.verification = verify_grounded_answer(
            draft_answer=final_answer,
            sql_results=state.sql_results,
            kb_passages=state.kb_passages,
            has_kb_documents=state.has_kb_documents,
        )
        if answer_failed:
            state.verification["status"] = "needs_review"
            state.verification["grounded"] = False
            state.verification["warnings"].append("The agent did not complete the analytical answer.")
        ver_ms = round((time.perf_counter() - t_ver) * 1000, 2)
        step_counter += 1
        state.trace.append(
            TraceStep(
                step=step_counter,
                tool_name="verify_answer (auto)",
                arguments={"mode": "deterministic_grounding_check"},
                status="success",
                observation_summary=_summarize_observation("verify_answer", state.verification),
                duration_ms=ver_ms,
            )
        )

        table_obj: QueryTable | None = None
        sql_str: str | None = None
        if state.latest_success_sql:
            sql_str = state.latest_success_sql.get("sql")
            table_obj = QueryTable(
                columns=state.latest_success_sql.get("columns", []),
                rows=state.latest_success_sql.get("rows", []),
                row_count=state.latest_success_sql.get("row_count", 0),
                truncated=state.latest_success_sql.get("truncated", False),
                result_limited=state.latest_success_sql.get("result_limited", False),
            )

        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        token_usage = TokenUsage(**usage_totals) if has_usage else None

        return ChatResponse(
            answer=final_answer,
            sql=sql_str,
            table=table_obj,
            chart=state.chart_config,
            trace=state.trace,
            token_usage=token_usage,
            latency_ms=latency_ms,
            verification=state.verification,
        )
