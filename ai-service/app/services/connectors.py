"""Bounded readers. Connector output is a raw frame with original column labels."""
import io
import json
import re
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlparse

import httpx
import pandas as pd
from openpyxl import load_workbook
import xlrd

from app.config import settings
from app.database import normalize_workspace_id
from app.services.ingestion_service import IngestionError, read_dataset, _validate_size


@dataclass
class SourceData:
    frame: pd.DataFrame
    sheets: list[str]
    sheet: str | None = None


class DataConnector(Protocol):
    def read(self, payload: bytes, filename: str, config: dict) -> SourceData: ...


class RemoteConnector(DataConnector, Protocol):
    snapshot_filename: str

    def fetch(self, workspace: str, config: dict) -> tuple[bytes, dict]: ...


def read_xls(content: bytes, sheet_name: str | None = None) -> pd.DataFrame:
    workbook = xlrd.open_workbook(file_contents=content, on_demand=True, formatting_info=True)
    try:
        sheet = workbook.sheet_by_name(sheet_name) if sheet_name else workbook.sheet_by_index(0)
        if sheet.nrows > settings.max_dataset_rows + 1 or sheet.ncols > settings.max_dataset_columns or sheet.nrows * sheet.ncols > settings.max_dataset_cells + sheet.ncols:
            raise IngestionError("Dataset exceeds the configured row or column limit.")
        def value(cell):
            if cell.ctype == xlrd.XL_CELL_DATE:
                return xlrd.xldate_as_datetime(cell.value, workbook.datemode)
            if cell.ctype == xlrd.XL_CELL_NUMBER and cell.value.is_integer():
                number = int(cell.value)
                fmt = workbook.format_map[workbook.xf_list[cell.xf_index].format_key].format_str
                if number >= 0 and re.fullmatch(r"0{2,}", fmt):
                    return str(number).zfill(len(fmt))
                return number
            return cell.value if cell.ctype != xlrd.XL_CELL_EMPTY else None
        return pd.DataFrame([[value(cell) for cell in sheet.row(i)] for i in range(sheet.nrows)], dtype=object)
    finally:
        workbook.release_resources()


class FileConnector:
    def read(self, payload: bytes, filename: str, config: dict) -> SourceData:
        _validate_size(payload)
        ext = Path(filename).suffix.lower()
        sheets = []
        try:
            if ext == ".xlsx":
                with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                    if sum(item.file_size for item in archive.infolist()) > settings.max_upload_size_mb * 5 * 1024 * 1024:
                        raise IngestionError("حجم محتوای اکسل بیش از حد مجاز است.")
                workbook = load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
                try:
                    sheets = workbook.sheetnames
                finally:
                    workbook.close()
            elif ext == ".xls":
                workbook = xlrd.open_workbook(file_contents=payload, on_demand=True)
                try:
                    sheets = workbook.sheet_names()
                finally:
                    workbook.release_resources()
        except IngestionError:
            raise
        except Exception as exc:
            raise IngestionError("فایل اکسل معتبر نیست. فایل را بررسی کنید.") from exc
        sheet = config.get("sheet") or (sheets[0] if sheets else None)
        if sheet and sheet not in sheets:
            raise IngestionError("برگه انتخاب‌شده در فایل وجود ندارد.")
        encoding = config.get("encoding")
        if encoding not in (None, "utf-8-sig", "utf-16", "cp1256", "windows-1252"):
            raise IngestionError("کدگذاری فایل معتبر نیست.")
        return SourceData(read_dataset(filename, payload, sheet, encoding), sheets, sheet)


class SheetsConnector:
    snapshot_filename = "google-sheets.json"

    def fetch(self, workspace: str, config: dict) -> tuple[bytes, dict]:
        return fetch_sheets(workspace, config)

    def read(self, payload: bytes, filename: str, config: dict) -> SourceData:
        try:
            snapshot = json.loads(payload)
            rows = snapshot["rows"]
            if not rows or not rows[0]:
                raise IngestionError("برگه انتخاب‌شده خالی است.")
            columns = len(rows[0])
            if len(rows) - 1 > settings.max_dataset_rows or columns > settings.max_dataset_columns or len(rows) * columns > settings.max_dataset_cells + columns or any(len(row) > columns for row in rows):
                raise IngestionError("تعداد سطر یا ستون بیش از حد مجاز است یا عنوان ستون وجود ندارد.")
            return SourceData(pd.DataFrame([row + [None] * (columns - len(row)) for row in rows[1:]], columns=rows[0], dtype=object), snapshot["sheets"], snapshot["sheet"])
        except (TypeError, KeyError, ValueError) as exc:
            if isinstance(exc, IngestionError):
                raise
            raise IngestionError("داده دریافتی از گوگل شیت معتبر نیست.") from exc


REMOTE_CONNECTORS: dict[str, RemoteConnector] = {"sheets": SheetsConnector()}
CONNECTORS: dict[str, DataConnector] = {"csv": FileConnector(), "excel": FileConnector(), **REMOTE_CONNECTORS}


def spreadsheet_id(link: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]{10,200}", link):
        return link
    parsed = urlparse(link)
    match = re.fullmatch(r"/spreadsheets/d/([A-Za-z0-9_-]{10,200})(?:/.*)?", parsed.path)
    if parsed.scheme != "https" or parsed.netloc != "docs.google.com" or not match:
        raise IngestionError("لینک معتبر Google Sheets را وارد کنید.")
    return match[1]


def sheets_account(workspace: str):
    from google.oauth2 import service_account
    path = settings.sheets_credentials_files.get(workspace)
    if not path:
        raise IngestionError("اتصال گوگل شیت برای این کسب‌وکار تنظیم نشده است. با مدیر سیستم تماس بگیرید.")
    try:
        return service_account.Credentials.from_service_account_file(path, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    except Exception as exc:
        raise IngestionError("اعتبارنامه گوگل شیت در سرور معتبر نیست.") from exc


def validate_sheets_configuration() -> None:
    accounts = set()
    for workspace in settings.sheets_credentials_files:
        if normalize_workspace_id(workspace) != workspace:
            raise RuntimeError("Sheets credentials must use canonical workspace IDs.")
        try:
            email = sheets_account(workspace).service_account_email
        except IngestionError:
            raise RuntimeError("Invalid Google Sheets credential configuration.") from None
        if email in accounts:
            raise RuntimeError("Each workspace requires a distinct Google Sheets service account.")
        accounts.add(email)


def _google_get(path: str, token: str, params: dict) -> dict:
    for attempt in range(3):
        try:
            with httpx.stream("GET", f"https://sheets.googleapis.com/v4/spreadsheets/{path}", params=params, headers={"Authorization": f"Bearer {token}"}, timeout=20) as response:
                if response.status_code in (429, 500, 502, 503, 504):
                    raise httpx.TransportError("temporary")
                if response.status_code in (401, 403, 404):
                    raise IngestionError("دسترسی خواندن برگه برقرار نیست. فایل را با حساب نمایش‌داده‌شده به اشتراک بگذارید.")
                if not response.is_success:
                    raise IngestionError("خواندن گوگل شیت ناموفق بود. نشانی و برگه را بررسی کنید.")
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > settings.max_upload_size_mb * 1024 * 1024:
                        raise IngestionError("حجم داده گوگل شیت بیش از حد مجاز است.")
                return json.loads(data)
        except (httpx.TransportError, json.JSONDecodeError):
            if attempt == 2:
                raise IngestionError("ارتباط با گوگل موقتاً برقرار نیست. دوباره تلاش کنید.") from None
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def fetch_sheets(workspace: str, config: dict) -> tuple[bytes, dict]:
    from google.auth.transport.requests import Request
    credentials = sheets_account(workspace)
    try:
        credentials.refresh(Request())
    except Exception as exc:
        raise IngestionError("احراز هویت گوگل ناموفق بود. بعداً دوباره تلاش کنید.") from exc
    identifier = spreadsheet_id(config["spreadsheet_id"])
    metadata = _google_get(identifier, credentials.token, {"fields": "sheets(properties(title))"})
    sheets = [item["properties"]["title"] for item in metadata.get("sheets", [])]
    sheet = config.get("sheet") or (sheets[0] if sheets else None)
    if sheet not in sheets:
        raise IngestionError("برگه انتخاب‌شده در گوگل شیت وجود ندارد.")
    # Read the entire used range; bounded streaming rejects oversized responses.
    area = "'" + sheet.replace("'", "''") + "'"
    data = _google_get(identifier + "/values/" + quote(area, safe=""), credentials.token, {"valueRenderOption": "FORMATTED_VALUE"})
    payload = json.dumps({"rows": data.get("values", []), "sheets": sheets, "sheet": sheet}, ensure_ascii=False).encode()
    _validate_size(payload)
    return payload, {"spreadsheet_id": identifier, "sheet": sheet}
