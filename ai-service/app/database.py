import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from app.config import settings


class WorkspaceIDError(ValueError):
    """Raised when a workspace identifier is invalid."""


def normalize_workspace_id(workspace_id: str | None = None) -> str:
    value = settings.default_workspace if workspace_id is None else workspace_id
    normalized = value.lower()
    if not normalized or any(not (c.isalnum() or c in ("_", "-")) for c in normalized):
        raise WorkspaceIDError("Workspace ID must contain only letters, numbers, underscores, or hyphens.")
    return normalized


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection(read_only: bool = False, db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or settings.resolved_db_path
    if read_only:
        uri = f"{target.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target), check_same_thread=False)

    conn.row_factory = sqlite3.Row
    if not read_only:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(db_path: Path | None = None) -> None:
    conn = get_connection(read_only=False, db_path=db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS _meta_workspaces (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS _meta_datasets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                dataset_name TEXT NOT NULL,
                table_name TEXT NOT NULL UNIQUE,
                original_filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                columns_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'ready',
                created_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES _meta_workspaces(id)
            );

            CREATE TABLE IF NOT EXISTS _meta_kb_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                file_type TEXT NOT NULL,
                chunk_count INTEGER NOT NULL,
                char_count INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'ready',
                created_at TEXT NOT NULL,
                FOREIGN KEY (workspace_id) REFERENCES _meta_workspaces(id)
            );

            CREATE TABLE IF NOT EXISTS _meta_kb_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                document_id INTEGER NOT NULL,
                workspace_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                FOREIGN KEY (document_id) REFERENCES _meta_kb_documents(id) ON DELETE CASCADE
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS _meta_kb_chunks_fts USING fts5(
                content,
                filename UNINDEXED,
                workspace_id UNINDEXED,
                chunk_id UNINDEXED,
                tokenize='unicode61'
            );
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO _meta_workspaces (id, name, created_at)
            VALUES (?, ?, ?)
            """,
            (normalize_workspace_id(), "Default Workspace", utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def ensure_workspace(workspace_id: str | None = None, db_path: Path | None = None) -> str:
    clean_ws = normalize_workspace_id(workspace_id)
    conn = get_connection(read_only=False, db_path=db_path)
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO _meta_workspaces (id, name, created_at)
            VALUES (?, ?, ?)
            """,
            (clean_ws, clean_ws.replace("_", " ").title(), utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()
    return clean_ws
