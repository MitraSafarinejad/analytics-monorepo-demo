from typing import Any
from itertools import combinations
import logging
from app.database import get_connection, normalize_workspace_id
from app.services.ingestion_service import list_datasets


logger = logging.getLogger(__name__)


def _detect_potential_joins(datasets: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Detect columns that share joinable names across multiple tables (e.g., customer_id, product_id)."""
    col_to_tables: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for ds in datasets:
        for col in ds["columns"]:
            name = col["name"].lower()
            if name.endswith("_id") or name in {"id", "sku", "email", "region", "date", "order_date"}:
                col_to_tables.setdefault(name, []).append((ds, col))

    joins: list[dict[str, str]] = []
    for col_name, tables in col_to_tables.items():
        for (left, left_col), (right, right_col) in combinations(tables, 2):
            if left_col.get("sqlite_type") != right_col.get("sqlite_type"):
                continue
            left_unique = left_col.get("distinct_count") == left["row_count"] and left["row_count"] > 0
            right_unique = right_col.get("distinct_count") == right["row_count"] and right["row_count"] > 0
            if left_unique or right_unique:
                joins.append(
                    {
                        "left_table": left["table_name"],
                        "right_table": right["table_name"],
                        "column": col_name,
                        "cardinality": "one_to_one" if left_unique and right_unique else "one_to_many" if left_unique else "many_to_one",
                    }
                )
    return joins


def get_database_schema(
    workspace_id: str = "default",
    include_sample_rows: bool = True,
    table_names: list[str] | None = None,
) -> dict[str, Any]:
    workspace_id = normalize_workspace_id(workspace_id)
    datasets = list_datasets(workspace_id)
    if table_names is not None:
        requested = {name.casefold() for name in table_names}
        datasets = [ds for ds in datasets if ds["table_name"].casefold() in requested]
        if len(datasets) != len(requested):
            return {"status": "error", "error": "One or more requested tables are unavailable in this workspace."}
    if not datasets:
        return {
            "status": "empty",
            "workspace_id": workspace_id,
            "tables": [],
            "potential_joins": [],
            "message": "No datasets have been uploaded to this workspace yet.",
        }

    tables_info: list[dict[str, Any]] = []
    conn = get_connection(read_only=True)
    try:
        for ds in datasets:
            table_name = ds["table_name"]
            sample_rows: list[dict[str, Any]] = []
            if include_sample_rows:
                try:
                    rows = conn.execute(f'SELECT * FROM "{table_name}" LIMIT 3').fetchall()
                    sample_rows = [dict(r) for r in rows]
                except Exception:
                    logger.warning("Could not read schema sample", extra={"table_name": table_name})
                    sample_rows = []

            tables_info.append(
                {
                    "table_name": table_name,
                    "dataset_name": ds["dataset_name"],
                    "original_filename": ds["original_filename"],
                    "row_count": ds["row_count"],
                    "columns": ds["columns"],
                    "sample_rows": sample_rows,
                }
            )
    finally:
        conn.close()

    return {
        "status": "success",
        "workspace_id": workspace_id,
        "table_count": len(tables_info),
        "tables": tables_info,
        "potential_joins": _detect_potential_joins(datasets),
    }
