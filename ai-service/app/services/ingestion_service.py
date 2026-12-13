import io
import json
import re
import warnings
from pathlib import Path
from typing import Any

import pandas as pd
from pypdf import PdfReader

from app.config import settings
from app.database import ensure_workspace, get_connection, utc_now_iso
from app.storage.local_storage import sanitize_identifier, save_uploaded_file

ALLOWED_DATASET_EXTS = {".csv", ".xlsx", ".xls"}
ALLOWED_KB_EXTS = {".txt", ".md", ".pdf"}
DATE_HINT_PATTERN = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}|^\d{1,2}[-/]\d{1,2}[-/]\d{2,4}")


class IngestionError(ValueError):
    """Raised when an uploaded dataset or document cannot be processed."""


def _validate_size(content: bytes) -> None:
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if not content:
        raise IngestionError("Uploaded file is empty.")
    if len(content) > max_bytes:
        raise IngestionError(f"File exceeds maximum allowed size of {settings.max_upload_size_mb} MB.")


def _deduplicate_columns(raw_columns: list[Any]) -> list[str]:
    seen: dict[str, int] = {}
    result: list[str] = []
    for idx, col in enumerate(raw_columns):
        base = sanitize_identifier(col if pd.notna(col) else f"col_{idx + 1}", fallback=f"col_{idx + 1}")
        if base in seen:
            seen[base] += 1
            result.append(f"{base}_{seen[base]}")
        else:
            seen[base] = 1
            result.append(base)
    return result


def _normalize_dataframe(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    df = df.dropna(how="all").copy()
    if df.empty or len(df.columns) == 0:
        raise IngestionError("Dataset contains no usable rows or columns.")

    df.columns = _deduplicate_columns(list(df.columns))
    profiles: list[dict[str, Any]] = []

    for col in df.columns:
        series = df[col]
        semantic_type = "text"

        # Convert native datetime columns to ISO strings for reliable SQLite queries
        if pd.api.types.is_datetime64_any_dtype(series):
            df[col] = series.dt.strftime("%Y-%m-%d")
            semantic_type = "date"
        elif pd.api.types.is_bool_dtype(series):
            semantic_type = "boolean"
        elif pd.api.types.is_numeric_dtype(series):
            semantic_type = "numeric"
        else:
            # Clean whitespace in string columns
            non_null = series.dropna().astype(str).str.strip()
            # Detect date-like string columns safely
            if not non_null.empty:
                sample_str = non_null.head(50)
                date_matches = sample_str.apply(lambda v: bool(DATE_HINT_PATTERN.match(v))).mean()
                if date_matches >= 0.8 or "date" in col or "time" in col:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        parsed = pd.to_datetime(non_null, errors="coerce", format="mixed")
                    if parsed.notna().mean() >= 0.85:
                        full_parsed = pd.to_datetime(series, errors="coerce", format="mixed")
                        df[col] = full_parsed.dt.strftime("%Y-%m-%d")
                        semantic_type = "date"

        col_series = df[col]
        non_null_vals = col_series.dropna()
        distinct_count = int(non_null_vals.nunique())
        null_count = int(col_series.isna().sum())

        if semantic_type == "text" and distinct_count <= max(25, int(len(df) * 0.25)):
            semantic_type = "categorical"

        sqlite_type = (
            "REAL"
            if pd.api.types.is_float_dtype(col_series)
            else "INTEGER"
            if pd.api.types.is_integer_dtype(col_series)
            else "TEXT"
        )

        profile: dict[str, Any] = {
            "name": col,
            "sqlite_type": sqlite_type,
            "semantic_type": semantic_type,
            "null_count": null_count,
            "distinct_count": distinct_count,
            "sample_values": [str(v)[:60] for v in non_null_vals.unique()[:5]],
        }

        if semantic_type == "numeric" and not non_null_vals.empty:
            profile["min"] = round(float(non_null_vals.min()), 4)
            profile["max"] = round(float(non_null_vals.max()), 4)
        elif semantic_type == "date" and not non_null_vals.empty:
            profile["min"] = str(non_null_vals.min())
            profile["max"] = str(non_null_vals.max())

        profiles.append(profile)

    return df, profiles


def _generate_unique_table_name(conn, workspace_id: str, filename: str) -> str:
    stem = Path(filename).stem
    base = sanitize_identifier(stem, fallback="dataset")
    candidate = base
    suffix = 2
    while True:
        exists_meta = conn.execute(
            "SELECT 1 FROM _meta_datasets WHERE table_name = ?", (candidate,)
        ).fetchone()
        exists_sqlite = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (candidate,)
        ).fetchone()
        if not exists_meta and not exists_sqlite:
            return candidate
        candidate = f"{base}_{suffix}"
        suffix += 1


def ingest_dataset(filename: str, content: bytes, workspace_id: str | None = None) -> dict[str, Any]:
    ws = ensure_workspace(workspace_id or settings.default_workspace)
    _validate_size(content)

    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_DATASET_EXTS:
        raise IngestionError(f"Unsupported dataset format '{ext}'. Allowed: CSV, XLSX.")

    try:
        if ext == ".csv":
            df = None
            for encoding in ("utf-8-sig", "utf-8", "latin-1"):
                try:
                    df = pd.read_csv(io.BytesIO(content), encoding=encoding)
                    break
                except UnicodeDecodeError:
                    continue
            if df is None:
                raise IngestionError("Could not decode CSV file with supported encodings.")
        else:
            df = pd.read_excel(io.BytesIO(content), engine="openpyxl")
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(f"Failed to parse structured file: {exc}") from exc

    df, column_profiles = _normalize_dataframe(df)
    stored_path = save_uploaded_file(ws, "datasets", filename, content)

    conn = get_connection(read_only=False)
    try:
        table_name = _generate_unique_table_name(conn, ws, filename)
        df.to_sql(table_name, conn, if_exists="fail", index=False)

        created_at = utc_now_iso()
        cursor = conn.execute(
            """
            INSERT INTO _meta_datasets (
                workspace_id, dataset_name, table_name, original_filename,
                stored_path, row_count, columns_json, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', ?)
            """,
            (
                ws,
                Path(filename).stem,
                table_name,
                filename,
                str(stored_path),
                int(len(df)),
                json.dumps(column_profiles, ensure_ascii=False),
                created_at,
            ),
        )
        conn.commit()
        dataset_id = cursor.lastrowid
    finally:
        conn.close()

    return {
        "id": dataset_id,
        "workspace_id": ws,
        "dataset_name": Path(filename).stem,
        "table_name": table_name,
        "original_filename": filename,
        "row_count": int(len(df)),
        "columns": column_profiles,
        "status": "ready",
        "created_at": created_at,
    }


def _extract_text(filename: str, content: bytes) -> tuple[str, str]:
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_KB_EXTS:
        raise IngestionError(f"Unsupported document format '{ext}'. Allowed: PDF, TXT, MD.")

    if ext in {".txt", ".md"}:
        for encoding in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                text = content.decode(encoding)
                return text.strip(), ext.lstrip(".")
            except UnicodeDecodeError:
                continue
        raise IngestionError("Could not decode text file.")

    try:
        reader = PdfReader(io.BytesIO(content))
        pages = []
        for idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                pages.append(f"[Page {idx}]\n{page_text}")
        full_text = "\n\n".join(pages).strip()
        return full_text, "pdf"
    except Exception as exc:
        raise IngestionError(f"Failed to extract text from PDF: {exc}") from exc


def _chunk_text(text: str, chunk_size: int = 750, overlap: int = 120) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > chunk_size:
            if current:
                chunks.append(current.strip())
                current = ""
            start = 0
            while start < len(para):
                end = min(len(para), start + chunk_size)
                chunks.append(para[start:end].strip())
                if end == len(para):
                    break
                start = max(0, end - overlap)
        elif len(current) + len(para) + 2 <= chunk_size:
            current = f"{current}\n\n{para}".strip()
        else:
            if current:
                chunks.append(current.strip())
            tail = current[-overlap:] if overlap and len(current) > overlap else ""
            current = f"{tail}\n\n{para}".strip() if tail else para

    if current:
        chunks.append(current.strip())

    return [c for c in chunks if c]


def ingest_knowledge_document(filename: str, content: bytes, workspace_id: str | None = None) -> dict[str, Any]:
    ws = ensure_workspace(workspace_id or settings.default_workspace)
    _validate_size(content)

    text, file_type = _extract_text(filename, content)
    if not text:
        raise IngestionError("No readable text could be extracted from this document.")

    chunks = _chunk_text(text)
    stored_path = save_uploaded_file(ws, "knowledge_base", filename, content)

    conn = get_connection(read_only=False)
    try:
        created_at = utc_now_iso()
        cur = conn.execute(
            """
            INSERT INTO _meta_kb_documents (
                workspace_id, filename, stored_path, file_type,
                chunk_count, char_count, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'ready', ?)
            """,
            (ws, filename, str(stored_path), file_type, len(chunks), len(text), created_at),
        )
        doc_id = cur.lastrowid

        for idx, chunk in enumerate(chunks):
            c_cur = conn.execute(
                """
                INSERT INTO _meta_kb_chunks (document_id, workspace_id, filename, chunk_index, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_id, ws, filename, idx, chunk),
            )
            chunk_id = c_cur.lastrowid
            conn.execute(
                """
                INSERT INTO _meta_kb_chunks_fts (content, filename, workspace_id, chunk_id)
                VALUES (?, ?, ?, ?)
                """,
                (chunk, filename, ws, str(chunk_id)),
            )

        conn.commit()
    finally:
        conn.close()

    return {
        "id": doc_id,
        "workspace_id": ws,
        "filename": filename,
        "file_type": file_type,
        "chunk_count": len(chunks),
        "char_count": len(text),
        "status": "ready",
        "created_at": created_at,
    }


def list_datasets(workspace_id: str | None = None) -> list[dict[str, Any]]:
    ws = workspace_id or settings.default_workspace
    conn = get_connection(read_only=False)
    try:
        rows = conn.execute(
            """
            SELECT id, workspace_id, dataset_name, table_name, original_filename,
                   row_count, columns_json, status, created_at
            FROM _meta_datasets
            WHERE workspace_id = ?
            ORDER BY id DESC
            """,
            (ws,),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "workspace_id": r["workspace_id"],
                "dataset_name": r["dataset_name"],
                "table_name": r["table_name"],
                "original_filename": r["original_filename"],
                "row_count": r["row_count"],
                "columns": json.loads(r["columns_json"]),
                "status": r["status"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def list_kb_documents(workspace_id: str | None = None) -> list[dict[str, Any]]:
    ws = workspace_id or settings.default_workspace
    conn = get_connection(read_only=False)
    try:
        rows = conn.execute(
            """
            SELECT id, workspace_id, filename, file_type, chunk_count, char_count, status, created_at
            FROM _meta_kb_documents
            WHERE workspace_id = ?
            ORDER BY id DESC
            """,
            (ws,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()