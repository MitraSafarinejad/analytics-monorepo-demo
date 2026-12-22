import io
import csv
import json
import re
import warnings
import math
import zipfile
import hashlib
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import load_workbook
from pypdf import PdfReader

from app.config import settings
from app.database import ensure_workspace, get_connection, normalize_workspace_id, utc_now_iso
from app.storage.local_storage import sanitize_identifier, save_uploaded_file
from app.text_normalization import normalize_search_text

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
    used: set[str] = set()
    result: list[str] = []
    for idx, col in enumerate(raw_columns):
        base = sanitize_identifier(col if pd.notna(col) else f"col_{idx + 1}", fallback=f"col_{idx + 1}")
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base[:60 - len(str(suffix)) - 1]}_{suffix}"
            suffix += 1
        used.add(candidate)
        result.append(candidate)
    return result


def _normalize_dataframe(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    df = df.replace("", None).dropna(how="all").copy()
    if df.empty or len(df.columns) == 0:
        raise IngestionError("Dataset contains no usable rows or columns.")
    if len(df) > settings.max_dataset_rows or len(df.columns) > settings.max_dataset_columns or df.size > settings.max_dataset_cells:
        raise IngestionError("Dataset exceeds the configured row or column limit.")

    original_names = [str(value) if pd.notna(value) else "" for value in df.columns]
    df.columns = _deduplicate_columns(list(df.columns))
    profiles: list[dict[str, Any]] = []

    for col, original_name in zip(df.columns, original_names):
        series = df[col]
        semantic_type = "text"
        notices: list[str] = []

        # Convert native datetime columns to ISO strings for reliable SQLite queries
        if pd.api.types.is_datetime64_any_dtype(series) or all(isinstance(v, (date, datetime)) for v in series.dropna()) and not series.dropna().empty:
            df[col] = series.map(lambda v: None if pd.isna(v) else v.isoformat())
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
                is_identifier = (
                    col in {"id", "sku", "zip", "postal_code", "phone", "code", "شناسه", "کد", "شماره"}
                    or col.endswith(("_id", "_code", "_sku", "_شناسه", "_کد", "_شماره"))
                    or col.startswith(("شناسه_", "کد_", "شماره_"))
                )
                has_leading_zero = non_null.str.match(r"^[+-]?[0۰٠]\d+$").any()
                if is_identifier or has_leading_zero:
                    semantic_type = "identifier"
                    df[col] = series.map(lambda v: None if pd.isna(v) else str(v))
                elif date_matches >= 0.8 or "date" in col or "time" in col:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        parsed = pd.to_datetime(non_null, errors="coerce", format="mixed")
                    # Ambiguous day/month values and invalid dates stay intact.
                    iso_dates = non_null.str.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$").all()
                    if parsed.notna().all() and iso_dates:
                        df[col] = pd.to_datetime(series, errors="coerce", format="mixed").dt.strftime("%Y-%m-%d")
                        semantic_type = "date"
                    else:
                        notices.append("Date-like values were preserved as text because their format or validity is inconsistent.")
                elif non_null.str.fullmatch(r"[+-]?\d+").all():
                    integers = non_null.map(int)
                    if all(-(2**63) <= value < 2**63 for value in integers):
                        df[col] = integers.astype("Int64").reindex(series.index)
                        semantic_type = "numeric"
                    else:
                        notices.append("Large integers were preserved as text to avoid overflow.")
                elif non_null.str.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?").all():
                    numbers = pd.to_numeric(non_null, errors="coerce")
                    if numbers.notna().all() and all(math.isfinite(value) for value in numbers):
                        df[col] = numbers.reindex(series.index)
                        semantic_type = "numeric"
                    else:
                        notices.append("Non-finite or out-of-range numeric values were preserved as text.")
                elif non_null.str.lower().isin({"true", "false"}).all():
                    df[col] = non_null.str.lower().map({"true": True, "false": False}).astype("boolean").reindex(series.index)
                    semantic_type = "boolean"

        if semantic_type in {"text", "identifier"}:
            df[col] = df[col].map(lambda v: None if pd.isna(v) else str(v))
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
            if pd.api.types.is_integer_dtype(col_series) or pd.api.types.is_bool_dtype(col_series)
            else "TEXT"
        )

        profile: dict[str, Any] = {
            "name": col,
            "original_name": original_name,
            "warnings": notices,
            "sqlite_type": sqlite_type,
            "semantic_type": semantic_type,
            "null_count": null_count,
            "distinct_count": distinct_count,
            "sample_values": [str(v)[:60] for v in non_null_vals.unique()[:5]],
        }

        if semantic_type == "numeric" and not non_null_vals.empty:
            profile["min"] = int(non_null_vals.min()) if sqlite_type == "INTEGER" else float(non_null_vals.min())
            profile["max"] = int(non_null_vals.max()) if sqlite_type == "INTEGER" else float(non_null_vals.max())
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


def _read_xlsx(content: bytes, sheet_name: str | None = None) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(item.file_size for item in archive.infolist()) > settings.max_upload_size_mb * 5 * 1024 * 1024:
            raise IngestionError("Expanded Excel file exceeds the permitted size.")
    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = workbook[sheet_name] if sheet_name else workbook.worksheets[0]
        if sheet.max_column and sheet.max_column > settings.max_dataset_columns:
            raise IngestionError("Dataset exceeds the configured column limit.")
        records = []
        for index, row in enumerate(sheet.iter_rows()):
            if index > settings.max_dataset_rows or len(row) > settings.max_dataset_columns or index * len(row) > settings.max_dataset_cells:
                raise IngestionError("Dataset exceeds the configured row or column limit.")
            values = []
            for cell in row:
                value = cell.value
                # Excel stores zero-padded identifiers as numbers plus a display format.
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    fmt = getattr(cell, "number_format", "")
                    if fmt and re.fullmatch(r"0{2,}", fmt):
                        value = str(value).zfill(len(fmt))
                values.append(value)
            records.append(values)
        return pd.DataFrame(records, dtype=object)
    finally:
        workbook.close()


def read_dataset(filename: str, content: bytes, sheet_name: str | None = None, encoding: str | None = None) -> pd.DataFrame:
    _validate_size(content)

    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_DATASET_EXTS:
        raise IngestionError("فرمت فایل پشتیبانی نمی‌شود. فایل CSV، XLSX یا XLS انتخاب کنید.")

    try:
        if ext == ".csv":
            df = None
            candidates = (encoding,) if encoding else ("utf-16",) if content.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "cp1256", "windows-1252")
            for candidate in candidates:
                try:
                    decoded = content.decode(candidate)
                    if "\x00" in decoded:
                        raise IngestionError("فایل CSV دارای محتوای نامعتبر است.")
                    try:
                        dialect = csv.Sniffer().sniff(decoded[:8192], delimiters=",;\t")
                    except csv.Error:
                        dialect = csv.excel
                    reader = csv.reader(io.StringIO(decoded, newline=""), dialect=dialect, strict=True)
                    header = next((row for row in reader if row), [])
                    if not header or len(header) > settings.max_dataset_columns:
                        raise IngestionError("Dataset exceeds the configured column limit or has no header.")
                    max_rows = min(settings.max_dataset_rows, settings.max_dataset_cells // len(header))
                    records = [header]
                    for row in reader:
                        if not row:
                            continue
                        if len(records) > max_rows:
                            raise IngestionError("Dataset exceeds the configured row or column limit.")
                        if len(row) != len(header):
                            raise IngestionError("تعداد ستون‌های یک سطر با عنوان ستون‌ها برابر نیست.")
                        records.append(row)
                    df = pd.DataFrame(records, dtype=object)
                    break
                except UnicodeDecodeError:
                    continue
            if df is None:
                raise IngestionError("Could not decode CSV file with supported encodings.")
        elif ext == ".xlsx":
            df = _read_xlsx(content, sheet_name)
        else:
            from app.services.connectors import read_xls
            df = read_xls(content, sheet_name)
    except IngestionError:
        raise
    except Exception as exc:
        message = "Legacy XLS: فایل اکسل معتبر نیست." if ext == ".xls" else "فایل خوانده نشد. ساختار و فرمت فایل را بررسی کنید."
        raise IngestionError(message) from exc

    if df.empty:
        raise IngestionError("Dataset contains no usable rows or columns.")
    headers = df.iloc[0].tolist()
    df = df.iloc[1:].copy()
    df.columns = headers
    return df


def ingest_dataset(filename: str, content: bytes, workspace_id: str | None = None) -> dict[str, Any]:
    ws = ensure_workspace(workspace_id)
    df = read_dataset(filename, content)
    df, column_profiles = _normalize_dataframe(df)
    fingerprint = hashlib.sha256(content).hexdigest()
    conn = get_connection(read_only=False)
    stored_path = None
    try:
        stored_path = save_uploaded_file(ws, "datasets", filename, content)
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("""SELECT s.dataset_id,s.id AS source_id FROM _meta_import_fingerprints f JOIN _meta_data_sources s ON s.workspace_id=f.workspace_id AND s.id=f.source_id
            WHERE f.workspace_id=? AND f.digest=? AND s.dataset_id IS NOT NULL ORDER BY s.id LIMIT 1""", (ws, fingerprint)).fetchone()
        if existing:
            now = utc_now_iso()
            conn.execute("INSERT INTO _meta_sync_runs(workspace_id,source_id,started_at,finished_at,status,skipped) VALUES (?,?,?,?,'success',?)", (ws, existing["source_id"], now, now, len(df)))
            conn.commit()
            stored_path.unlink(missing_ok=True)
            return next(ds for ds in list_datasets(ws) if ds["id"] == existing["dataset_id"])
        table_name = _generate_unique_table_name(conn, ws, filename)
        definitions = ", ".join(f'"{p["name"]}" {p["sqlite_type"]}' for p in column_profiles)
        placeholders = ", ".join("?" for _ in column_profiles)
        conn.execute(f'CREATE TABLE "{table_name}" ({definitions})')
        conn.executemany(
            f'INSERT INTO "{table_name}" VALUES ({placeholders})',
            (tuple(None if pd.isna(v) else v.item() if hasattr(v, "item") else v for v in row)
             for row in df.itertuples(index=False, name=None)),
        )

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
        dataset_id = cursor.lastrowid
        source = conn.execute("""INSERT INTO _meta_data_sources(workspace_id,dataset_id,name,kind,schema_json,last_success_at,fingerprint)
            VALUES (?,?,?,?,?,?,?)""", (ws, dataset_id, Path(filename).stem, "csv" if Path(filename).suffix.lower() == ".csv" else "excel", json.dumps([p["name"] for p in column_profiles]), created_at, fingerprint))
        conn.execute("INSERT INTO _meta_import_fingerprints VALUES (?,?,?)", (ws, source.lastrowid, fingerprint))
        conn.execute("""INSERT INTO _meta_sync_runs(workspace_id,source_id,started_at,finished_at,status,inserted)
            VALUES (?,?,?,?,'success',?)""", (ws, source.lastrowid, created_at, created_at, len(df)))
        conn.commit()
    except Exception:
        conn.rollback()
        if stored_path is not None:
            stored_path.unlink(missing_ok=True)
        raise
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
        char_count = 0
        for idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                pages.append(f"[Page {idx}]\n{page_text}")
                char_count += len(pages[-1])
                if char_count > settings.max_document_chars:
                    raise IngestionError("Extracted document exceeds the permitted character limit.")
        full_text = "\n\n".join(pages).strip()
        return full_text, "pdf"
    except Exception as exc:
        raise IngestionError(f"Failed to extract text from PDF: {exc}") from exc


def _chunk_text(text: str, chunk_size: int = 750, overlap: int = 120) -> list[str]:
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError("Chunk overlap must be smaller than chunk size.")
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_size)
        if end < len(text):
            minimum = start + max(overlap + 1, chunk_size // 2)
            boundary = text.rfind("\n\n", minimum, end)
            if boundary < minimum:
                boundary = max(text.rfind("\n", minimum, end), text.rfind(" ", minimum, end))
            if boundary >= minimum:
                end = boundary
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(text):
            break
        start = max(start + 1, end - overlap)
        boundary = text.find(" ", start, min(end, start + 40))
        if boundary >= start:
            start = boundary + 1
    return chunks


def ingest_knowledge_document(filename: str, content: bytes, workspace_id: str | None = None) -> dict[str, Any]:
    ws = ensure_workspace(workspace_id)
    _validate_size(content)

    text, file_type = _extract_text(filename, content)
    if not text:
        raise IngestionError("No readable text could be extracted from this document.")
    if len(text) > settings.max_document_chars:
        raise IngestionError("Extracted document exceeds the permitted character limit.")

    chunks = _chunk_text(text)
    conn = get_connection(read_only=False)
    stored_path = None
    try:
        stored_path = save_uploaded_file(ws, "knowledge_base", filename, content)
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
                (normalize_search_text(chunk), filename, ws, str(chunk_id)),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        if stored_path is not None:
            stored_path.unlink(missing_ok=True)
        raise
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
    ws = normalize_workspace_id(workspace_id)
    conn = get_connection(read_only=True)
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
    ws = normalize_workspace_id(workspace_id)
    conn = get_connection(read_only=True)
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
