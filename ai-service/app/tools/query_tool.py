from typing import Any
import sqlglot
from sqlglot import exp

from app.config import settings
from app.database import get_connection
from app.services.ingestion_service import list_datasets

FORBIDDEN_EXPRESSIONS = tuple(
    node
    for node in (
        getattr(exp, "Insert", None),
        getattr(exp, "Update", None),
        getattr(exp, "Delete", None),
        getattr(exp, "Drop", None),
        getattr(exp, "Alter", None),
        getattr(exp, "Create", None),
        getattr(exp, "Command", None),
        getattr(exp, "Pragma", None),
        getattr(exp, "Attach", None),
        getattr(exp, "Detach", None),
        getattr(exp, "Transaction", None),
        getattr(exp, "Commit", None),
        getattr(exp, "Rollback", None),
        getattr(exp, "Merge", None),
        getattr(exp, "TruncateTable", None),
        getattr(exp, "Set", None),
        getattr(exp, "LoadData", None),
    )
    if node is not None
)


class SQLSecurityError(ValueError):
    """Raised when a SQL query violates security or workspace isolation rules."""


def _get_allowed_tables(workspace_id: str) -> set[str]:
    datasets = list_datasets(workspace_id)
    return {ds["table_name"].lower() for ds in datasets}


def validate_and_rewrite_sql(
    sql: str,
    workspace_id: str = "default",
    row_limit: int | None = None,
) -> str:
    if not sql or not sql.strip():
        raise SQLSecurityError("SQL query is empty.")

    limit = row_limit or settings.sql_row_limit
    cleaned_sql = sql.strip()

    try:
        expressions = [e for e in sqlglot.parse(cleaned_sql, read="sqlite") if e is not None]
    except Exception as exc:
        raise SQLSecurityError(f"SQL syntax error while parsing: {exc}") from exc

    if len(expressions) != 1:
        raise SQLSecurityError(
            f"Only a single SELECT statement is allowed (received {len(expressions)} statements)."
        )

    parsed = expressions[0]
    if not isinstance(parsed, (exp.Select, exp.Union)):
        raise SQLSecurityError(
            f"Only SELECT queries are permitted. Rejected statement type: {type(parsed).__name__}."
        )

    # Walk entire AST to block any nested write/DDL/pragma/command nodes
    for node in parsed.walk():
        if isinstance(node, FORBIDDEN_EXPRESSIONS):
            raise SQLSecurityError(f"Forbidden SQL operation detected: {type(node).__name__}.")

    # Collect CTE names so they are not mistaken for physical tables
    cte_names = {
        cte.alias_or_name.lower()
        for cte in parsed.find_all(exp.CTE)
        if cte.alias_or_name
    }

    allowed_tables = _get_allowed_tables(workspace_id)
    if not allowed_tables:
        raise SQLSecurityError(
            "No datasets exist in the active workspace. Please upload a CSV or Excel dataset first."
        )

    referenced_tables = {
        tbl.name.lower()
        for tbl in parsed.find_all(exp.Table)
        if tbl.name
    }
    physical_tables = referenced_tables - cte_names

    if not physical_tables:
        raise SQLSecurityError("Query must reference at least one uploaded dataset table.")

    unauthorized = sorted(t for t in physical_tables if t not in allowed_tables)
    if unauthorized:
        raise SQLSecurityError(
            f"Access denied to table(s): {', '.join(unauthorized)}. "
            f"Allowed tables in workspace '{workspace_id}': {', '.join(sorted(allowed_tables))}."
        )

    # Enforce row limit cap safely at the AST level
    limit_node = parsed.args.get("limit")
    if limit_node is None:
        parsed = parsed.limit(limit)
    else:
        limit_expr = limit_node.expression
        if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
            if int(limit_expr.this) > limit:
                parsed = parsed.limit(limit)
        else:
            parsed = parsed.limit(limit)

    return parsed.sql(dialect="sqlite")


def _compute_numeric_summary(columns: list[str], rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Pre-compute exact aggregates so the LLM never miscalculates sums or averages."""
    summary: dict[str, dict[str, float]] = {}
    if not rows:
        return summary

    for col in columns:
        nums = [
            float(r[col])
            for r in rows
            if isinstance(r.get(col), (int, float)) and not isinstance(r.get(col), bool)
        ]
        if nums and len(nums) >= max(1, len(rows) // 2):
            summary[col] = {
                "sum": round(sum(nums), 4),
                "avg": round(sum(nums) / len(nums), 4),
                "min": round(min(nums), 4),
                "max": round(max(nums), 4),
                "count": len(nums),
            }
    return summary


def execute_sql_query(
    sql: str,
    workspace_id: str = "default",
    row_limit: int | None = None,
) -> dict[str, Any]:
    limit = row_limit or settings.sql_row_limit
    try:
        safe_sql = validate_and_rewrite_sql(sql, workspace_id=workspace_id, row_limit=limit)
    except SQLSecurityError as exc:
        return {
            "status": "error",
            "error_type": "security_or_validation",
            "error": str(exc),
            "sql": sql,
        }

    conn = get_connection(read_only=True)
    try:
        cursor = conn.execute(safe_sql)
        columns = [desc[0] for desc in (cursor.description or [])]
        raw_rows = cursor.fetchall()
        rows = [dict(r) for r in raw_rows]
    except Exception as exc:
        return {
            "status": "error",
            "error_type": "execution_error",
            "error": f"SQLite execution failed: {exc}",
            "sql": safe_sql,
        }
    finally:
        conn.close()

    return {
        "status": "success",
        "sql": safe_sql,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": len(rows) >= limit,
        "numeric_summary": _compute_numeric_summary(columns, rows),
    }