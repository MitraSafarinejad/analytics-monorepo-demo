from typing import Any
from app.database import get_connection, normalize_workspace_id
from app.services.ingestion_service import list_datasets


def _detect_potential_joins(datasets: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Detect columns that share joinable names across multiple tables (e.g., customer_id, product_id)."""
    col_to_tables: dict[str, list[str]] = {}
    for ds in datasets:
        table = ds["table_name"]
        for col in ds["columns"]:
            name = col["name"].lower()
            if name.endswith("_id") or name in {"id", "sku", "email", "region", "date", "order_date"}:
                col_to_tables.setdefault(name, []).append(table)

    joins: list[dict[str, str]] = []
    for col_name, tables in col_to_tables.items():
        if len(tables) >= 2:
            for i in range(len(tables) - 1):
                joins.append(
                    {
                        "left_table": tables[i],
                        "right_table": tables[i + 1],
                        "column": col_name,
                    }
                )
    return joins


def get_database_schema(
    workspace_id: str = "default",
    include_sample_rows: bool = True,
) -> dict[str, Any]:
    workspace_id = normalize_workspace_id(workspace_id)
    datasets = list_datasets(workspace_id)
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
