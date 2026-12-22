"""Deterministic mapping, normalization and row validation."""
import math
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import jdatetime
import pandas as pd

from app.services.ingestion_service import IngestionError, _normalize_dataframe
from app.text_normalization import normalize_search_text

ROLES = {
    "transaction_date": ("date", "order date", "transaction date", "invoice date", "تاریخ", "تاریخ فروش", "تاریخ تراکنش", "تاریخ فاکتور"),
    "invoice_id": ("invoice id", "invoice number", "order id", "transaction id", "شماره فاکتور", "شناسه فاکتور", "شناسه سفارش", "شماره سفارش"),
    "revenue": ("revenue", "sales", "amount", "order amount", "total amount", "مبلغ", "فروش", "مبلغ فروش", "درآمد", "مبلغ فاکتور"),
    "cost": ("cost", "unit cost", "expense", "هزینه", "بهای تمام شده", "قیمت خرید"),
    "product": ("product", "product name", "product id", "sku", "محصول", "کالا", "نام کالا", "کد کالا"),
    "quantity": ("quantity", "qty", "تعداد", "مقدار"),
    "customer": ("customer", "customer id", "customer name", "مشتری", "نام مشتری", "شناسه مشتری", "کد مشتری"),
    "branch": ("branch", "region", "store", "شعبه", "منطقه", "فروشگاه"),
    "payment_method": ("payment method", "payment type", "روش پرداخت", "نوع پرداخت"),
}

NUMERIC_ROLES = {"revenue", "cost", "quantity"}
IDENTIFIER_ROLES = {"invoice_id", "product", "customer"}
_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يك", "01234567890123456789یک")


def normal_text(value) -> str:
    return unicodedata.normalize("NFKC", str(value)).translate(_TRANSLATION).strip()


def column_text(value) -> str:
    return re.sub(r"[\W_]+", " ", normalize_search_text(str(value))).strip()


def suggest_roles(columns: list[str], originals: list[str]) -> dict[str, str]:
    suggestions = {}
    for name, original in zip(columns, originals):
        label = re.sub(r"\b(?:ریال|تومان|rial|toman|irr|irt)\b", "", column_text(original)).strip()
        matches = [role for role, aliases in ROLES.items() if label in {column_text(alias) for alias in aliases}]
        if len(matches) == 1 and matches[0] not in suggestions.values():
            suggestions[name] = matches[0]
    return suggestions


def parse_date(value, calendar: str, date_order: str = "auto") -> str:
    if isinstance(value, (date, datetime)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    text = normal_text(value)
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T]00:00:00)?", text)
    if match:
        year, month, day = map(int, match.groups())
    else:
        match = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text)
        if not match:
            raise ValueError("invalid_date")
        first, second, year = map(int, match.groups())
        if date_order == "dmy" or date_order == "auto" and first > 12:
            day, month = first, second
        elif date_order == "mdy" or date_order == "auto" and second > 12:
            month, day = first, second
        else:
            raise ValueError("invalid_date")
    if calendar == "jalali" or calendar == "auto" and 1200 <= year <= 1599:
        return jdatetime.date(year, month, day).togregorian().isoformat()
    if calendar == "auto" and not 1700 <= year <= 9999:
        raise ValueError("invalid_date")
    return date(year, month, day).isoformat()


def parse_number(value, currency: str | None = None):
    text = normal_text(value).replace("٬", ",").replace("٫", ".").replace("−", "-")
    units = {"ریال": "rial", "تومان": "toman", "rial": "rial", "toman": "toman", "irr": "rial", "irt": "toman"}
    for label, unit in units.items():
        if text.lower().endswith(label):
            if currency != unit:
                raise ValueError("currency_mismatch")
            text = text[:-len(label)].strip()
            break
    if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", text):
        raise ValueError("invalid_number")
    try:
        number = Decimal(text.replace(",", ""))
        if currency == "toman":
            number *= 10
        if number == number.to_integral_value():
            if not -(2**63) <= number < 2**63:
                raise ValueError("invalid_number")
            return int(number)
        if currency in ("rial", "toman"):
            raise ValueError("invalid_number")
        result = float(number)
        if not math.isfinite(result):
            raise ValueError("invalid_number")
        return result
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("invalid_number") from exc


ERRORS = {
    "required": "مقدار ضروری خالی است. ستون مشخص‌شده را تکمیل کنید.",
    "invalid_date": "تاریخ معتبر نیست. تاریخ را به صورت سال/ماه/روز وارد کنید یا ترتیب روز و ماه را تنظیم کنید.",
    "invalid_number": "مقدار عددی معتبر نیست. جداکننده‌ها و ارقام را بررسی کنید.",
    "currency_mismatch": "واحد پول با واحد انتخاب‌شده یکسان نیست.",
    "duplicate_key": "شناسه رکورد تکراری و مقادیر آن متفاوت است. شناسه یکتا را بررسی کنید.",
    "duplicate": "رکورد تکراری است و دوباره وارد نمی‌شود.",
    "possible_duplicate": "سطر کاملاً تکراری است. برای تشخیص قطعی رکورد، شناسه یکتا انتخاب کنید.",
}


def _python_value(value):
    return None if pd.isna(value) else value.item() if hasattr(value, "item") else value


def inspect_frame(frame: pd.DataFrame) -> dict:
    if len(frame) > 0:
        clean, profiles = _normalize_dataframe(frame)
        originals = [profile["original_name"] for profile in profiles]
        names = list(clean.columns)
        raw = frame.replace("", None).dropna(how="all").head(8)
        mapping = suggest_roles(names, originals)
        for index, profile in enumerate(profiles):
            role = mapping.get(profile["name"])
            if role != "transaction_date":
                continue
            for value in raw.iloc[:, index].dropna():
                try:
                    parse_date(value, "auto")
                    profile.update(semantic_type="date", sqlite_type="TEXT")
                    break
                except ValueError:
                    continue
        return {"columns": profiles, "mapping": mapping, "rows": [[_python_value(v) for v in row] for row in raw.itertuples(index=False, name=None)], "row_count": len(clean)}
    raise IngestionError("هیچ سطر داده‌ای در فایل وجود ندارد.")


def identity(row: tuple, indexes: list[int]) -> tuple:
    return tuple(normal_text(row[index]) if row[index] is not None else None for index in indexes)


def prepare_frame(frame: pd.DataFrame, options: dict, keys: list[str]) -> dict:
    # Keep physical row numbers before dropping completely empty rows.
    raw = frame.replace("", None).dropna(how="all").copy()
    normalized, profiles = _normalize_dataframe(raw)
    names = list(normalized.columns)
    roles = options.get("roles", {})
    required = set(options.get("required", [])) | set(keys)
    if not set(roles) <= set(names) or not set(roles.values()) <= set(ROLES) or len(set(roles.values())) != len(roles) or not required <= set(names) or len(set(keys)) != len(keys):
        raise IngestionError("تطبیق ستون‌ها یا شناسه یکتا معتبر نیست. دوباره بررسی کنید.")
    currency = options.get("currency")
    calendar = options.get("calendar", "auto")
    date_order = options.get("date_order", "auto")
    if calendar not in ("auto", "jalali", "gregorian") or currency not in (None, "rial", "toman", "unspecified"):
        raise IngestionError("تنظیمات تاریخ یا واحد پول معتبر نیست.")
    if set(roles.values()) & {"revenue", "cost"} and currency is None:
        raise IngestionError("واحد پول ستون‌های مبلغ را انتخاب کنید.")
    errors = []
    rows = []
    rejected = skipped = possible_duplicates = 0
    conflicting_keys = False
    indexes = [names.index(key) for key in keys]
    seen = {}
    seen_rows = set()
    for position, (original_row, normalized_row) in enumerate(zip(raw.itertuples(index=False, name=None), normalized.itertuples(index=False, name=None))):
        row = list(map(_python_value, normalized_row))
        issues = []
        for index, (name, value) in enumerate(zip(names, original_row)):
            role = roles.get(name)
            if pd.isna(value) or not str(value).strip():
                row[index] = None
                if name in required:
                    issues.append((name, "required"))
                continue
            try:
                if role == "transaction_date":
                    row[index] = parse_date(value, calendar, date_order)
                elif role in NUMERIC_ROLES:
                    unit = currency if role in {"revenue", "cost"} else None
                    header = column_text(profiles[index]["original_name"])
                    if role != "quantity" and (("تومان" in header or "toman" in header) and unit != "toman" or ("ریال" in header or "rial" in header) and unit != "rial"):
                        raise ValueError("currency_mismatch")
                    row[index] = parse_number(value, unit)
                elif role in IDENTIFIER_ROLES or name in keys:
                    row[index] = normal_text(value)
                elif isinstance(row[index], str):
                    row[index] = normal_text(row[index])
            except ValueError as exc:
                issues.append((name, str(exc) if str(exc) in ERRORS else "invalid_date" if role == "transaction_date" else "invalid_number"))
        row = tuple(row)
        row_number = int(raw.index[position] - frame.index[0]) + 2
        key = identity(row, indexes)
        if not issues and keys and key in seen:
            if seen[key] == row:
                skipped += 1
                if len(errors) < 200:
                    errors.append({"row": row_number, "column": ", ".join(keys), "code": "duplicate", "message": ERRORS["duplicate"]})
                continue
            conflicting_keys = True
            issues.append((", ".join(keys), "duplicate_key"))
        if issues:
            rejected += 1
            for name, code in issues:
                if len(errors) < 200:
                    errors.append({"row": row_number, "column": name, "code": code, "message": ERRORS[code]})
            continue
        if keys:
            seen[key] = row
        elif row in seen_rows:
            possible_duplicates += 1
            if len(errors) < 200:
                errors.append({"row": row_number, "column": "—", "code": "possible_duplicate", "message": ERRORS["possible_duplicate"]})
        seen_rows.add(row)
        rows.append(row)
    # Profile the transformed values without asking a model to infer or change them.
    for index, profile in enumerate(profiles):
        values = [row[index] for row in rows if row[index] is not None]
        role = roles.get(names[index])
        if role in NUMERIC_ROLES:
            profile.update(semantic_type="numeric", sqlite_type="REAL" if any(isinstance(v, float) for v in values) else "INTEGER", currency_unit="rial" if role != "quantity" and currency in ("rial", "toman") else None, warnings=[])
        elif role == "transaction_date":
            profile.update(semantic_type="date", sqlite_type="TEXT", warnings=[])
        elif role in IDENTIFIER_ROLES or names[index] in keys:
            profile.update(semantic_type="identifier", sqlite_type="TEXT", warnings=[])
        profile.update(role=role, null_count=len(rows)-len(values), distinct_count=len(set(values)), sample_values=[str(v)[:60] for v in list(dict.fromkeys(values))[:5]])
        if role in NUMERIC_ROLES or role == "transaction_date":
            profile["min"] = min(values) if values else None
            profile["max"] = max(values) if values else None
    return {"names": names, "profiles": profiles, "rows": rows, "errors": errors, "rejected": rejected, "skipped": skipped, "total": len(raw), "conflicting_keys": conflicting_keys, "possible_duplicates": possible_duplicates}
