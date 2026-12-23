import sqlite3
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from app.config import settings
from app.text_normalization import normalize_search_text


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
    return conn


def init_db(db_path: Path | None = None) -> None:
    conn = get_connection(read_only=False, db_path=db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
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
            CREATE INDEX IF NOT EXISTS _meta_datasets_workspace ON _meta_datasets(workspace_id);
            CREATE INDEX IF NOT EXISTS _meta_documents_workspace ON _meta_kb_documents(workspace_id);
            CREATE INDEX IF NOT EXISTS _meta_chunks_workspace ON _meta_kb_chunks(workspace_id);
            CREATE TABLE IF NOT EXISTS _meta_migrations (name TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS _meta_data_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL REFERENCES _meta_workspaces(id),
                dataset_id INTEGER UNIQUE REFERENCES _meta_datasets(id),
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                config_json TEXT NOT NULL DEFAULT '{}',
                mapping_json TEXT NOT NULL DEFAULT '{}',
                schema_json TEXT NOT NULL DEFAULT '[]',
                keys_json TEXT NOT NULL DEFAULT '[]',
                strategy TEXT NOT NULL DEFAULT 'snapshot',
                interval_minutes INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'connected',
                revision INTEGER NOT NULL DEFAULT 0,
                last_success_at TEXT,
                next_sync_at TEXT,
                last_error TEXT,
                fingerprint TEXT,
                lease_token TEXT,
                lease_until TEXT,
                UNIQUE(workspace_id, id)
            );
            CREATE INDEX IF NOT EXISTS _meta_sources_due ON _meta_data_sources(next_sync_at, status);
            CREATE TABLE IF NOT EXISTS _meta_sync_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id TEXT NOT NULL,
                source_id INTEGER NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                inserted INTEGER NOT NULL DEFAULT 0,
                updated INTEGER NOT NULL DEFAULT 0,
                skipped INTEGER NOT NULL DEFAULT 0,
                rejected INTEGER NOT NULL DEFAULT 0,
                removed INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                stored_path TEXT,
                errors_json TEXT NOT NULL DEFAULT '[]',
                FOREIGN KEY(workspace_id, source_id) REFERENCES _meta_data_sources(workspace_id, id)
            );
            CREATE TABLE IF NOT EXISTS _meta_import_sessions (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL REFERENCES _meta_workspaces(id),
                source_id INTEGER,
                revision INTEGER,
                filename TEXT NOT NULL,
                kind TEXT NOT NULL,
                config_json TEXT NOT NULL,
                payload BLOB NOT NULL,
                expires_at TEXT NOT NULL,
                result_json TEXT,
                FOREIGN KEY(workspace_id, source_id) REFERENCES _meta_data_sources(workspace_id, id)
            );
            CREATE TABLE IF NOT EXISTS _meta_import_fingerprints (
                workspace_id TEXT NOT NULL,
                source_id INTEGER NOT NULL,
                digest TEXT NOT NULL,
                PRIMARY KEY(workspace_id, source_id, digest),
                FOREIGN KEY(workspace_id, source_id) REFERENCES _meta_data_sources(workspace_id,id)
            );
            CREATE INDEX IF NOT EXISTS _meta_fingerprint_lookup ON _meta_import_fingerprints(workspace_id,digest);
            CREATE TABLE IF NOT EXISTS _meta_dashboard_settings (
                workspace_id TEXT PRIMARY KEY REFERENCES _meta_workspaces(id),
                config_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS _meta_sync_runs_source_history ON _meta_sync_runs(workspace_id,source_id,id);
            """
        )
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM _meta_migrations WHERE name = 'data_sources_v1'").fetchone():
            conn.execute("""
                INSERT INTO _meta_data_sources(workspace_id,dataset_id,name,kind,last_success_at)
                SELECT workspace_id,id,dataset_name,
                    CASE WHEN lower(original_filename) LIKE '%.csv' THEN 'csv' ELSE 'excel' END,
                    created_at FROM _meta_datasets
            """)
            conn.execute("INSERT INTO _meta_migrations(name) VALUES ('data_sources_v1')")
        if not conn.execute("SELECT 1 FROM _meta_migrations WHERE name = 'source_fingerprints_v1'").fetchone():
            conn.execute("INSERT OR IGNORE INTO _meta_import_fingerprints SELECT workspace_id,id,fingerprint FROM _meta_data_sources WHERE fingerprint IS NOT NULL")
            for row in conn.execute("""SELECT s.id,s.workspace_id,d.stored_path FROM _meta_data_sources s JOIN _meta_datasets d ON d.id=s.dataset_id
                WHERE s.fingerprint IS NULL AND s.kind IN ('csv','excel')""").fetchall():
                try:
                    path = Path(row["stored_path"]).resolve()
                    root = (settings.resolved_upload_dir / row["workspace_id"] / "datasets").resolve()
                    if path.is_relative_to(root) and path.is_file() and path.stat().st_size <= settings.max_upload_size_mb * 1024 * 1024:
                        digest = hashlib.sha256(path.read_bytes()).hexdigest()
                        conn.execute("UPDATE _meta_data_sources SET fingerprint=? WHERE workspace_id=? AND id=?", (digest, row["workspace_id"], row["id"]))
                        conn.execute("INSERT OR IGNORE INTO _meta_import_fingerprints VALUES (?,?,?)", (row["workspace_id"], row["id"], digest))
                except OSError:
                    continue
            conn.execute("INSERT INTO _meta_migrations(name) VALUES ('source_fingerprints_v1')")
        if not conn.execute("SELECT 1 FROM _meta_migrations WHERE name = 'normalized_fts_v1'").fetchone():
            conn.execute("DELETE FROM _meta_kb_chunks_fts")
            chunks = conn.execute("SELECT id, content, filename, workspace_id FROM _meta_kb_chunks")
            conn.executemany(
                "INSERT INTO _meta_kb_chunks_fts(content, filename, workspace_id, chunk_id) VALUES (?, ?, ?, ?)",
                ((normalize_search_text(r["content"]), r["filename"], r["workspace_id"], str(r["id"])) for r in chunks),
            )
            conn.execute("INSERT INTO _meta_migrations(name) VALUES ('normalized_fts_v1')")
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
