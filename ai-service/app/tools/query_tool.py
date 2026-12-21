import math
import sqlite3
import time
from typing import Any
import sqlglot
from sqlglot import exp
from sqlglot.dialects.sqlite import SQLite
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, traverse_scope

from app.config import settings
from app.database import WorkspaceIDError, get_connection, normalize_workspace_id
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
FORBIDDEN_FUNCTIONS = {"load_extension", "readfile", "writefile", "fts3_tokenizer"}
MAX_SQL_CHARS = 32_000


class SQLSecurityError(ValueError):
    """Raised when a SQL query violates security or workspace isolation rules."""


def _get_allowed_tables(workspace_id: str) -> set[str]:
    datasets = list_datasets(workspace_id)
    return {
        ds["table_name"].lower()
        for ds in datasets
        if not ds["table_name"].lower().startswith(("_meta_", "sqlite_"))
    }


def _effective_row_limit(row_limit: int | None) -> int:
    if row_limit is None:
        return settings.sql_row_limit
    if row_limit <= 0:
        raise SQLSecurityError("Row limit must be positive.")
    return min(row_limit, settings.sql_row_limit)


def _physical_tables(parsed: exp.Expression) -> set[str]:
    # Resolve each reference in its own lexical scope. Normalize a copy for SQLite's
    # case-insensitive identifiers, preserving the original query and output aliases.
    cte_references: set[int] = set()
    try:
        normalized = normalize_identifiers(parsed.copy(), dialect="sqlite")
        for scope in traverse_scope(normalized):
            for node, source in scope.selected_sources.values():
                if (
                    isinstance(node, exp.Table)
                    and isinstance(source, Scope)
                    and not node.db
                    and not node.catalog
                ):
                    cte_references.add(id(node))
    except Exception as exc:
        raise SQLSecurityError("Unable to resolve SQL table references safely.") from exc

    tables: set[str] = set()
    for table in normalized.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise SQLSecurityError("Table-valued functions are not permitted.")
        if table.catalog or table.db not in ("", "main"):
            raise SQLSecurityError("Only tables in the main database are permitted.")
        if id(table) not in cte_references:
            tables.add(table.name.lower())
    return tables


def validate_and_rewrite_sql(
    sql: str,
    workspace_id: str = "default",
    row_limit: int | None = None,
) -> str:
    try:
        workspace_id = normalize_workspace_id(workspace_id)
    except WorkspaceIDError as exc:
        raise SQLSecurityError(str(exc)) from exc
    limit = _effective_row_limit(row_limit)
    safe_sql, _, _ = _validate_and_rewrite_sql(sql, workspace_id, limit)
    return safe_sql


def _validate_and_rewrite_sql(sql: str, workspace_id: str, limit: int) -> tuple[str, set[str], bool]:
    if not sql or not sql.strip():
        raise SQLSecurityError("SQL query is empty.")
    if len(sql) > MAX_SQL_CHARS:
        raise SQLSecurityError("SQL query exceeds the maximum permitted length.")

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
        if isinstance(node, exp.Anonymous) and node.name.lower() in FORBIDDEN_FUNCTIONS:
            raise SQLSecurityError(f"Forbidden SQL function: {node.name}.")

    allowed_tables = _get_allowed_tables(workspace_id)
    if not allowed_tables:
        raise SQLSecurityError(
            "No datasets exist in the active workspace. Please upload a CSV or Excel dataset first."
        )

    physical_tables = _physical_tables(parsed)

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
    explicitly_limited = next(parsed.find_all(exp.Limit, exp.Offset), None) is not None
    if limit_node is None:
        parsed = parsed.limit(limit)
    else:
        limit_expr = limit_node.expression
        if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
            if not 0 <= int(limit_expr.this) <= limit:
                parsed = parsed.limit(limit)
        else:
            parsed = parsed.limit(limit)

    # SQLite accepts named CTE columns even though SQLGlot's SQLite generator
    # disables them by default. Keep the column definitions when rewriting SQL.
    generator = SQLite().generator()
    generator.SUPPORTS_TABLE_ALIAS_COLUMNS = True
    try:
        return generator.generate(parsed), allowed_tables, explicitly_limited
    except Exception as exc:
        raise SQLSecurityError("SQL query could not be rewritten safely.") from exc


def _compute_numeric_summary(columns: list[str], rows: list[dict[str, Any]]) -> dict[str, dict[str, int | float]]:
    """Compute descriptive statistics for complete query results."""
    summary: dict[str, dict[str, int | float]] = {}
    if not rows:
        return summary

    for col in columns:
        nums = [r[col] for r in rows if r.get(col) is not None]
        if not nums or not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) for n in nums):
            continue
        try:
            total = sum(nums) if all(isinstance(n, int) for n in nums) else math.fsum(nums)
        except OverflowError:
            continue
        summary[col] = {
            "sum": total,
            "avg": total / len(nums),
            "min": min(nums),
            "max": max(nums),
            "count": len(nums),
        }
    return summary


def execute_sql_query(
    sql: str,
    workspace_id: str = "default",
    row_limit: int | None = None,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    try:
        workspace_id = normalize_workspace_id(workspace_id)
        limit = _effective_row_limit(row_limit)
        safe_sql, allowed_tables, explicitly_limited = _validate_and_rewrite_sql(sql, workspace_id, limit)
    except (SQLSecurityError, WorkspaceIDError) as exc:
        return {
            "status": "error",
            "error_type": "security_or_validation",
            "error": str(exc),
            "sql": sql,
        }

    authorization_denied = False

    def authorize(action: int, arg1: str | None, arg2: str | None, db: str | None, _source: str | None) -> int:
        nonlocal authorization_denied
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            # SQLite may omit the database name for table-only reads (e.g. COUNT(*)).
            if db in (None, "main") and (arg1 or "").lower() in allowed_tables:
                return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() not in FORBIDDEN_FUNCTIONS:
            return sqlite3.SQLITE_OK
        authorization_denied = True
        return sqlite3.SQLITE_DENY

    conn = get_connection(read_only=True)
    try:
        timeout = min(settings.sql_query_timeout_seconds, max(0.001, timeout_seconds)) if timeout_seconds is not None else settings.sql_query_timeout_seconds
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, settings.sql_max_value_bytes)
        conn.execute(f"PRAGMA busy_timeout = {max(1, int(timeout * 1000))}")
        conn.set_authorizer(authorize)
        deadline = time.monotonic() + timeout
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        cursor = conn.execute(safe_sql)
        columns = [desc[0] for desc in (cursor.description or [])]
        if len({col.casefold() for col in columns}) != len(columns):
            raise ValueError("Result column names must be unique. Assign distinct SQL aliases.")
        raw_rows = cursor.fetchall()
        rows = [dict(r) for r in raw_rows]
        if any(isinstance(value, bytes) or isinstance(value, float) and not math.isfinite(value)
               for row in rows for value in row.values()):
            raise ValueError("Result contains binary or non-finite values. Cast or filter them in SQL.")
    except Exception as exc:
        error_code = getattr(exc, "sqlite_errorcode", None)
        error_type = "execution_error"
        message = f"SQLite execution failed: {exc}"
        if authorization_denied:
            error_type = "security_or_validation"
            message = "SQL query attempted to access a restricted table, function or operation."
        elif error_code == sqlite3.SQLITE_INTERRUPT:
            error_type = "query_timeout"
            message = f"SQL query exceeded the {timeout:g}-second execution timeout."
        elif error_code == sqlite3.SQLITE_TOOBIG:
            error_type = "resource_limit"
            message = "SQL query exceeded the maximum permitted value or row size."
        return {
            "status": "error",
            "error_type": error_type,
            "error": message,
            "sql": safe_sql,
        }
    finally:
        conn.close()

    # Reaching the cap may mean more rows exist. Explicit LIMIT/OFFSET can also
    # select a subset. Never offer statistics over these rows as dataset totals.
    may_be_truncated = len(rows) >= limit
    result_limited = explicitly_limited or may_be_truncated
    return {
        "status": "success",
        "sql": safe_sql,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "truncated": may_be_truncated,
        "result_limited": result_limited,
        "numeric_summary": {} if result_limited else _compute_numeric_summary(columns, rows),
    }
