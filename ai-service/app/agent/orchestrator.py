import time
from dataclasses import dataclass, field
from typing import Any

from google.genai import types

from app.agent.prompts import build_system_prompt
from app.config import settings
from app.database import normalize_workspace_id
from app.models import ChatResponse, QueryTable, TokenUsage, TraceStep
from app.services.gemini_service import GeminiConfigError, GeminiService
from app.services.ingestion_service import list_datasets, list_kb_documents
from app.tools.chart_tool import build_chart_config
from app.tools.knowledge_tool import search_knowledge_base
from app.tools.query_tool import execute_sql_query
from app.tools.schema_tool import get_database_schema
from app.tools.verification_tool import verify_grounded_answer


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
                "query_database result. Never pass raw data arrays; specify only column names and chart type."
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
                        description="Exact column name from the latest SQL query for the X-axis or labels.",
                    ),
                    "y_columns": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.STRING),
                        description="One or more exact numeric column names from the latest SQL query.",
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
    has_kb_documents: bool = False
    sql_results: list[dict[str, Any]] = field(default_factory=list)
    latest_success_sql: dict[str, Any] | None = None
    kb_passages: list[dict[str, Any]] = field(default_factory=list)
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
    if tool_name == "query_database" and result.get("status") == "success":
        rows = result.get("rows", [])
        return {
            "status": "success",
            "sql": result.get("sql"),
            "columns": result.get("columns", []),
            "row_count": result.get("row_count", 0),
            "truncated": result.get("truncated", False),
            "rows": rows[:40],
            "rows_omitted_for_context": max(0, len(rows) - 40),
            "numeric_summary": result.get("numeric_summary", {}),
        }
    if tool_name == "create_chart" and result.get("status") == "success":
        return {
            "status": "success",
            "chart_type": result.get("chart_type"),
            "series_count": result.get("series_count"),
            "point_count": result.get("point_count"),
            "message": "Chart configuration successfully generated and attached to the response.",
        }
    return result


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
            return "Verified: claims grounded in executed query results."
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
            result = search_knowledge_base(
                query=str(args.get("query", "")),
                workspace_id=state.workspace_id,
                top_k=top_k,
            )
            if result.get("passages"):
                state.kb_passages.extend(result["passages"])
            return result

        if tool_name == "get_database_schema":
            include_samples = bool(args.get("include_sample_rows", True))
            return get_database_schema(
                workspace_id=state.workspace_id,
                include_sample_rows=include_samples,
            )

        if tool_name == "query_database":
            result = execute_sql_query(
                sql=str(args.get("sql", "")),
                workspace_id=state.workspace_id,
            )
            state.sql_results.append(result)
            if result.get("status") == "success":
                state.latest_success_sql = result
            return result

        if tool_name == "create_chart":
            if not state.latest_success_sql:
                return {
                    "status": "error",
                    "error": "No successful SQL query result is available yet. Run query_database first.",
                }
            y_cols = args.get("y_columns") or []
            if isinstance(y_cols, str):
                y_cols = [y_cols]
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
            state.verification = result
            return result

        return {"status": "error", "error": f"Unknown tool: '{tool_name}'."}

    def run(self, question: str, workspace_id: str | None = None) -> ChatResponse:
        start_time = time.perf_counter()
        ws = normalize_workspace_id(workspace_id)

        datasets = list_datasets(ws)
        kb_docs = list_kb_documents(ws)

        state = AgentSessionState(
            workspace_id=ws,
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
        step_counter = 0

        try:
            for iteration in range(1, self.max_iterations + 1):
                response = self.gemini.generate(
                    contents=contents,
                    system_instruction=system_prompt,
                    tools=self.tools,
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
                    step_counter += 1
                    tool_name = fc.name
                    raw_args = dict(fc.args) if getattr(fc, "args", None) else {}

                    t0 = time.perf_counter()
                    tool_result = self._execute_tool(tool_name, raw_args, state)
                    duration_ms = round((time.perf_counter() - t0) * 1000, 2)

                    status = "error" if tool_result.get("status") == "error" else "success"
                    state.trace.append(
                        TraceStep(
                            step=step_counter,
                            tool_name=tool_name,
                            arguments=_sanitize_args(tool_name, raw_args),
                            status=status,
                            observation_summary=_summarize_observation(tool_name, tool_result),
                            duration_ms=duration_ms,
                        )
                    )

                    compact_payload = _compact_tool_output_for_llm(tool_name, tool_result)
                    tool_response_parts.append(
                        types.Part.from_function_response(
                            name=tool_name,
                            response=compact_payload,
                        )
                    )

                contents.append(types.Content(role="user", parts=tool_response_parts))

            # If loop hit max_iterations while still calling tools, force one final plain-text synthesis pass
            if not final_answer:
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
                )
                usage = self.gemini.extract_usage(synth_response)
                if usage:
                    has_usage = True
                    usage_totals["prompt_tokens"] += usage["prompt_tokens"]
                    usage_totals["candidates_tokens"] += usage["candidates_tokens"]
                    usage_totals["total_tokens"] += usage["total_tokens"]
                final_answer = _extract_text(synth_response)

        except GeminiConfigError as exc:
            final_answer = f"Configuration error: {exc}"
        except Exception as exc:
            final_answer = f"The analytics agent encountered an error while contacting Gemini: {exc}"

        if not final_answer:
            final_answer = (
                "I could not produce a final answer from the available data. "
                "Please check your uploaded datasets or try rephrasing the question."
            )

        # Automatic deterministic grounding check (0 extra LLM calls)
        if state.verification is None and state.sql_results:
            t_ver = time.perf_counter()
            state.verification = verify_grounded_answer(
                draft_answer=final_answer,
                sql_results=state.sql_results,
                kb_passages=state.kb_passages,
                has_kb_documents=state.has_kb_documents,
            )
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
