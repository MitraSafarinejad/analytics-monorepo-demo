import re
import uuid
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from app.config import settings
from app.database import normalize_workspace_id


def sanitize_filename(filename: str) -> str:
    base = Path(filename).name
    stem = re.sub(r"[^a-zA-Z0-9_\-.]+", "_", Path(base).stem).strip("._") or "file"
    suffix = re.sub(r"[^a-zA-Z0-9.]+", "", Path(base).suffix.lower())
    return f"{stem[:80]}{suffix}"


def sanitize_identifier(name: str, fallback: str = "col") -> str:
    normalized = unicodedata.normalize("NFKC", str(name)).translate(str.maketrans("يك۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "یک01234567890123456789"))
    cleaned = re.sub(r"[^\w]+", "_", normalized.strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned or cleaned.startswith(("_meta", "sqlite_")):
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
    unique_prefix = uuid.uuid4().hex
    stored_filename = f"{stamp}_{unique_prefix}_{safe_name}"

    target_dir = settings.resolved_upload_dir / normalize_workspace_id(workspace_id) / category
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / stored_filename
    try:
        with target_path.open("xb") as stream:
            stream.write(content)
    except FileExistsError:
        raise
    except OSError:
        target_path.unlink(missing_ok=True)
        raise
    return target_path
