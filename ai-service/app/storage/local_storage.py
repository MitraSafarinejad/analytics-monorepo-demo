import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from app.config import settings


def sanitize_filename(filename: str) -> str:
    base = Path(filename).name
    stem = re.sub(r"[^a-zA-Z0-9_\-.]+", "_", Path(base).stem).strip("._") or "file"
    suffix = re.sub(r"[^a-zA-Z0-9.]+", "", Path(base).suffix.lower())
    return f"{stem[:80]}{suffix}"


def sanitize_identifier(name: str, fallback: str = "col") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", str(name).strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned or cleaned.startswith("_meta"):
        cleaned = f"{fallback}_{cleaned}".strip("_")
    if cleaned[0].isdigit():
        cleaned = f"{fallback}_{cleaned}"
    return cleaned[:60]


def save_uploaded_file(
    workspace_id: str,
    category: Literal["datasets", "knowledge_base"],
    original_filename: str,
    content: bytes,
) -> Path:
    safe_name = sanitize_filename(original_filename)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    unique_prefix = uuid.uuid4().hex[:6]
    stored_filename = f"{stamp}_{unique_prefix}_{safe_name}"

    target_dir = settings.resolved_upload_dir / workspace_id / category
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / stored_filename
    target_path.write_bytes(content)
    return target_path