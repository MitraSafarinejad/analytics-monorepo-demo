"""Resolve source semantics and validate dimensional relationships in a read snapshot."""
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import re
from zoneinfo import ZoneInfo

from app.config import settings
from app.database import get_connection, ensure_workspace, utc_now_iso
from app.models import DashboardSettings


class MetricsError(ValueError):
    pass


# Confirmed semantic roles always take precedence. Exact legacy headers provide
# a conservative compatibility path for previously imported analytical tables.
NET_AMOUNT_NAMES = ("net_revenue", "net_sales", "درآمد_خالص", "فروش_خالص")
ALIASES = {
    "date": ("transaction_date", "order_date", "invoice_date", "date", "تاریخ", "تاریخ_فاکتور", "تاریخ_تراکنش", "تاریخ_فروش", "تاریخ_سفارش"),
    "invoice": ("order_id", "invoice_id", "invoice_number", "transaction_id", "شماره_فاکتور", "شناسه_سفارش", "شماره_سفارش", "شناسه_فاکتور"),
    "amount": (*NET_AMOUNT_NAMES, "order_amount", "total_sales", "gross_sales", "gross_revenue", "revenue", "sales_amount", "amount", "مبلغ_فروش", "مبلغ", "درآمد", "فروش_ناخالص", "درآمد_ناخالص", "کل_فروش"),
    "cost": ("total_cost", "cogs", "unit_cost", "cost", "هزینه", "بهای_تمام_شده"),
    "quantity": ("quantity", "qty", "تعداد", "مقدار"),
    "product": ("product_id", "sku", "product", "product_name", "کد_کالا", "کالا", "محصول", "نام_کالا", "نام_محصول"),
    "customer": ("customer_id", "customer", "customer_name", "شناسه_مشتری", "مشتری", "کد_مشتری", "نام_مشتری"),
    "branch": ("branch", "region", "store", "شعبه", "منطقه", "نام_شعبه"),
    "category": ("category", "product_category", "دسته_بندی", "دسته"),
    "status": ("status", "order_status", "invoice_status", "وضعیت"),
    "product_name": ("product_name", "نام_کالا", "نام_محصول"),
    "customer_name": ("customer_name", "نام_مشتری"),
    "product_key": ("product_id", "sku", "کد_کالا"),
    "customer_key": ("customer_id", "شناسه_مشتری", "کد_مشتری"),
}
ROLE_NAMES = {"date": "transaction_date", "invoice": "invoice_id", "amount": "revenue", "cost": "cost", "quantity": "quantity", "product": "product", "customer": "customer", "branch": "branch"}


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def numeric(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def as_date(value) -> date | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ].*)?", value):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(ZoneInfo("Asia/Tehran")).date() if parsed.tzinfo else parsed.date()
    except ValueError:
        return None


def identifier(value) -> str | None:
    return str(value).strip() if value is not None and str(value).strip() else None


@dataclass
class Dataset:
    id: int
    name: str
    table: str
    columns: dict[str, dict]
    row_count: int
    mapping: dict

    def resolve(self, role: str) -> str | None:
        confirmed = [name for name, column in self.columns.items() if ROLE_NAMES.get(role) and column.get("role") == ROLE_NAMES[role]]
        if len(confirmed) == 1:
            return confirmed[0]
        if len(confirmed) > 1:
            return None
        # A deliberately unmapped business role in a wizard-imported dataset
        # must stay unmapped. Exact auxiliary keys/labels may still be used.
        if role in ROLE_NAMES and "roles" in self.mapping:
            return None
        matches = [name for name in ALIASES[role] if name in self.columns]
        if role in ("product", "customer"):
            key_matches = [name for name in ALIASES[f"{role}_key"] if name in self.columns]
            if len(key_matches) == 1:
                return key_matches[0]
        if role == "amount":
            # Exact gross and net columns describe distinct measures.
            net = [name for name in matches if name in NET_AMOUNT_NAMES]
            gross = [name for name in matches if name not in NET_AMOUNT_NAMES]
            if len(net) == 1 and len(gross) == 1:
                matches = gross
            if len(matches) == 1 and matches[0] in ("amount", "مبلغ") and not any(name in self.columns for name in ALIASES["invoice"]):
                return None
        return matches[0] if len(matches) == 1 else None

    def resolve_all(self) -> dict[str, str]:
        return {role: column for role in ALIASES if (column := self.resolve(role)) is not None}

    def unit(self, column: str | None, fallback: str) -> str:
        return self.columns.get(column or "", {}).get("currency_unit") or fallback


def load_catalog(conn, workspace: str) -> list[Dataset]:
    rows = conn.execute("""SELECT d.id,d.dataset_name,d.table_name,d.columns_json,d.row_count,s.mapping_json
        FROM _meta_datasets d LEFT JOIN _meta_data_sources s ON s.dataset_id=d.id AND s.workspace_id=d.workspace_id
        WHERE d.workspace_id=? AND d.status='ready' ORDER BY d.id""", (workspace,))
    return [Dataset(r["id"], r["dataset_name"], r["table_name"], {c["name"]: c for c in json.loads(r["columns_json"])}, r["row_count"], json.loads(r["mapping_json"] or "{}")) for r in rows]


def load_settings(conn, workspace: str) -> DashboardSettings:
    row = conn.execute("SELECT config_json FROM _meta_dashboard_settings WHERE workspace_id=?", (workspace,)).fetchone()
    return DashboardSettings.model_validate_json(row[0]) if row else DashboardSettings()


def save_settings(workspace: str, config: DashboardSettings) -> dict:
    ensure_workspace(workspace)
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        catalog = {dataset.id: dataset for dataset in load_catalog(conn, workspace)}
        for dataset_id in (config.dataset_id, config.product_dataset_id, config.customer_dataset_id):
            if dataset_id is not None and dataset_id not in catalog:
                raise MetricsError("منبع انتخاب شده در این کسب‌وکار وجود ندارد.")
        if config.operating_expense_column:
            fact = catalog.get(config.dataset_id)
            if not fact or config.operating_expense_column not in fact.columns or config.operating_expense_column in (fact.resolve("cost"), fact.resolve("amount")) or fact.columns[config.operating_expense_column]["sqlite_type"] not in ("INTEGER", "REAL"):
                raise MetricsError("ستون هزینه تکمیلی معتبر نیست.")
        if config.net_mode == "separate":
            fact = catalog.get(config.dataset_id)
            if not fact or not config.net_amount_column or config.net_amount_column not in fact.columns or config.net_amount_column == fact.resolve("amount") or fact.columns[config.net_amount_column]["sqlite_type"] not in ("INTEGER", "REAL"):
                raise MetricsError("ستون جداگانه درآمد خالص معتبر نیست.")
        if config.net_mode == "completed" and not config.completed_status.strip():
            raise MetricsError("مقدار وضعیت سفارش تکمیل‌شده را وارد کنید.")
        conn.execute("INSERT INTO _meta_dashboard_settings VALUES (?,?,?) ON CONFLICT(workspace_id) DO UPDATE SET config_json=excluded.config_json,updated_at=excluded.updated_at", (workspace, config.model_dump_json(), utc_now_iso()))
        conn.commit()
        return config.model_dump()
    finally:
        conn.close()


def read_columns(conn, dataset: Dataset, columns: dict[str, str]) -> list[dict]:
    if not columns:
        return []
    if not set(columns.values()) <= set(dataset.columns):
        raise MetricsError("ساختار منبع داده تغییر کرده است.")
    projection = ",".join(f"{quote_identifier(column)} AS {quote_identifier(role)}" for role, column in columns.items())
    rows = conn.execute(f"SELECT {projection} FROM {quote_identifier(dataset.table)} LIMIT ?", (settings.max_dataset_rows + 1,)).fetchall()
    if len(rows) > settings.max_dataset_rows:
        raise MetricsError("حجم منبع برای محاسبه داشبورد بیش از حد مجاز است.")
    return [dict(row) for row in rows]


@dataclass
class SemanticModel:
    fact: Dataset | None
    config: DashboardSettings
    rows: list[dict] = field(default_factory=list)
    roles: dict[str, str] = field(default_factory=dict)
    relationships: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    amount_unit: str = "unspecified"
    net_unit: str = "unspecified"
    cost_unit: str = "unspecified"
    amount_basis: str = "line"
    row_grain: str = "unknown"
    cost_basis: str = "recorded"
    net_mode: str = "none"
    net_status: str = "completed"
    dates_valid: bool = False
    history_start: date | None = None
    invoice_valid: bool = False
    customer_valid: bool = False
    revenue_valid: bool = False
    net_valid: bool = False
    cost_valid: bool = False
    cogs_valid: bool = False
    expense_valid: bool = False
    blocked_dimensions: set[str] = field(default_factory=set)


def _business_rules(conn, workspace: str) -> tuple[bool, bool]:
    # Recognize the explicit, documented sample rule; arbitrary uploaded prose
    # cannot become executable SQL or financial formula instructions.
    chunks = conn.execute("SELECT content FROM _meta_kb_chunks WHERE workspace_id=? AND filename=? ORDER BY chunk_index LIMIT 30", (workspace, "business_kpi_rules.md"))
    text = " ".join(" ".join(r[0].casefold().split()) for r in chunks)
    net = "sum of `order_amount` only for orders where `status = 'completed'`" in text
    cogs = "sum(order_amount - (quantity * unit_cost))" in text and "on completed orders only" in text
    return net, cogs


def _pick_fact(catalog: list[Dataset], config: DashboardSettings) -> Dataset | None:
    if config.dataset_id:
        return next((dataset for dataset in catalog if dataset.id == config.dataset_id), None)
    candidates = []
    for dataset in catalog:
        roles = dataset.resolve_all()
        if not ("amount" in roles or "invoice" in roles or "quantity" in roles or "cost" in roles):
            continue
        # A product or customer lookup with only a unit cost is not a sales fact.
        if not ("amount" in roles or "invoice" in roles or "quantity" in roles or "date" in roles):
            continue
        score = sum(weight for role, weight in (("amount", 5), ("invoice", 4), ("date", 3), ("quantity", 2), ("customer", 1), ("product", 1)) if role in roles)
        candidates.append((score, dataset))
    if not candidates:
        return None
    best = max(score for score, _ in candidates)
    matched = [dataset for score, dataset in candidates if score == best]
    return matched[0] if len(matched) == 1 else None


def _relationship(conn, model: SemanticModel, catalog: list[Dataset], dimension: str) -> None:
    key = f"{dimension}_key"
    if key not in model.roles:
        return
    preferred = model.config.product_dataset_id if dimension == "product" else model.config.customer_dataset_id
    matches = []
    for dataset in catalog:
        if dataset.id == model.fact.id or preferred and dataset.id != preferred:
            continue
        roles = dataset.resolve_all()
        if key in roles and (f"{dimension}_name" in roles or dimension == "product" and ("category" in roles or "cost" in roles)):
            matches.append((dataset, roles))
    if len(matches) != 1:
        if matches:
            model.warnings.append("بیش از یک جدول مرجع برای محصول یا مشتری وجود دارد. در تنظیمات جدول مناسب را انتخاب کنید.")
        elif preferred:
            model.warnings.append("جدول مرجع انتخاب‌شده شناسه یا ستون مناسب برای اتصال ندارد.")
        return
    dataset, roles = matches[0]
    selected = {key: roles[key]}
    for role in (f"{dimension}_name", "category", "cost") if dimension == "product" else ("customer_name",):
        if role in roles:
            selected[role] = roles[role]
    lookup = {}
    for row in read_columns(conn, dataset, selected):
        value = identifier(row[key])
        if value is None or value in lookup:
            model.warnings.append("شناسه جدول مرجع یکتا نیست؛ اتصال جدول برای جلوگیری از شمارش مضاعف انجام نشد.")
            return
        lookup[value] = row
    keys = [identifier(row.get(key)) for row in model.rows]
    if any(value is None or value not in lookup for value in keys):
        model.warnings.append("بعضی شناسه‌ها در جدول مرجع پیدا نشدند؛ تفکیک این جدول در دسترس نیست.")
        return
    model.relationships.append({"dimension": dimension, "fact_dataset_id": model.fact.id, "fact_column": model.roles[key], "dimension_dataset_id": dataset.id, "dimension_column": roles[key], "cardinality": "one_to_one" if len(set(keys)) == len(keys) else "many_to_one", "validated": True})
    for row, value in zip(model.rows, keys):
        reference = lookup[value]
        if dimension == "product":
            row["product_label"] = identifier(reference.get("product_name")) or value
            if "category" in reference and not row.get("category"):
                row["category"] = reference["category"]
            if "cost" in reference and "cost" not in model.roles and roles["cost"] == "unit_cost":
                row["joined_unit_cost"] = reference["cost"]
        else:
            row["customer_label"] = identifier(reference.get("customer_name")) or value
    if dimension == "product" and "cost" not in model.roles and "cost" in roles and roles["cost"] == "unit_cost":
        model.cost_unit = dataset.unit(roles["cost"], model.config.legacy_currency)


def build_model(conn, workspace: str, catalog: list[Dataset], config: DashboardSettings) -> SemanticModel:
    fact = _pick_fact(catalog, config)
    model = SemanticModel(fact, config)
    if fact is None:
        if catalog:
            model.warnings.append("منبع اصلی فروش مشخص نیست. در تنظیمات داشبورد، جدول مناسب را انتخاب کنید.")
        return model
    roles = fact.resolve_all()
    model.roles = roles
    if config.operating_expense_column in fact.columns and config.operating_expense_column not in (roles.get("cost"), roles.get("amount")):
        roles["operating_expense"] = config.operating_expense_column
    if config.net_mode == "separate" and config.net_amount_column in fact.columns and config.net_amount_column != roles.get("amount"):
        roles["net_amount"] = config.net_amount_column
    elif config.net_mode == "auto" and "roles" not in fact.mapping and roles.get("amount") and roles["amount"] not in NET_AMOUNT_NAMES:
        net_columns = [name for name in NET_AMOUNT_NAMES if name in fact.columns]
        if len(net_columns) == 1:
            roles["net_amount"] = net_columns[0]
    model.rows = read_columns(conn, fact, roles)
    model.amount_unit = fact.unit(roles.get("amount"), config.legacy_currency)
    model.net_unit = fact.unit(roles.get("net_amount"), config.legacy_currency) if "net_amount" in roles else model.amount_unit
    model.cost_unit = fact.unit(roles.get("cost"), config.legacy_currency)
    net_rule, cost_rule = _business_rules(conn, workspace)
    model.net_mode = config.net_mode
    model.net_status = config.completed_status.strip().casefold()
    if model.net_mode == "auto":
        model.net_mode = "separate" if "net_amount" in roles else "already_net" if roles.get("amount") in NET_AMOUNT_NAMES else "completed" if net_rule and roles.get("amount") == "order_amount" and roles.get("status") == "status" else "none"
        if model.net_mode == "completed":
            model.net_status = "completed"
    _relationship(conn, model, catalog, "product")
    _relationship(conn, model, catalog, "customer")
    cost_rule = bool(cost_rule and roles.get("amount") == "order_amount" and roles.get("quantity") == "quantity" and model.net_mode == "completed" and (roles.get("cost") == "unit_cost" or any(row.get("joined_unit_cost") is not None for row in model.rows)))
    for row in model.rows:
        row["date"] = as_date(row.get("date"))
        for role in ("invoice", "customer", "product", "branch", "category", "status"):
            row[role] = identifier(row.get(role))
        for dimension in ("product", "customer"):
            if row.get(dimension) is not None and row.get(dimension + "_key") is not None:
                row.setdefault(dimension + "_label", identifier(row.get(dimension + "_name")) or row[dimension])
                row[dimension] = identifier(row[dimension + "_key"])
        for role in ("amount", "net_amount", "cost", "quantity", "joined_unit_cost", "operating_expense"):
            row[role] = numeric(row.get(role))
        # Normalize declared legacy monetary values to rials, but never convert
        # columns that ingestion has already normalized.
        for role, unit in (("amount", model.amount_unit), ("net_amount", model.net_unit), ("cost", model.cost_unit), ("joined_unit_cost", model.cost_unit), ("operating_expense", fact.unit(roles.get("operating_expense"), config.legacy_currency))):
            if unit == "toman" and row[role] is not None:
                row[role] *= 10
    if model.amount_unit == "toman":
        model.amount_unit = "rial"
    if model.net_unit == "toman":
        model.net_unit = "rial"
    if model.cost_unit == "toman":
        model.cost_unit = "rial"
    model.dates_valid = bool(model.rows and "date" in roles and all(row["date"] for row in model.rows))
    if model.dates_valid:
        model.history_start = min(row["date"] for row in model.rows)
    model.invoice_valid = bool(model.rows and "invoice" in roles and all(row["invoice"] for row in model.rows))
    if "date" in roles and not model.dates_valid:
        model.warnings.append("تاریخ بعضی رکوردها معتبر نیست؛ فقط مجموع کل داده‌ها قابل محاسبه است.")
    groups = {}
    if model.invoice_valid:
        for row in model.rows:
            groups.setdefault(row["invoice"], []).append(row)
    repeated = any(len(group) > 1 for group in groups.values())
    if model.invoice_valid:
        model.row_grain = "invoice" if not repeated else "order_line" if config.amount_grain == "line" or any(len({row["product"] for row in group if row["product"]}) > 1 for group in groups.values()) else "multi_row_invoice"
    model.amount_basis = config.amount_grain if config.amount_grain != "auto" else "uncertain" if repeated or "invoice" in roles and not model.invoice_valid else "invoice" if model.invoice_valid else "line"
    if model.amount_basis == "uncertain":
        model.warnings.append("شماره فاکتور تکراری یا ناقص است. نوع مبلغ سطر یا فاکتور را در تنظیمات مشخص کنید.")
    if repeated:
        if any(len({row["date"] for row in group}) > 1 for group in groups.values()):
            model.invoice_valid = False
            model.warnings.append("تاریخ یک فاکتور در چند سطر یکسان نیست؛ تعداد سفارش و مبلغ فاکتوری قابل اتکا نیست.")
        for dimension in ("product", "customer", "category", "branch"):
            if any(len({row[dimension] for row in group}) > 1 for group in groups.values()):
                model.blocked_dimensions.add(dimension)
    model.revenue_valid = bool(model.rows and "amount" in roles and all(row["amount"] is not None for row in model.rows) and model.amount_basis != "uncertain")
    model.net_valid = bool(model.rows and "net_amount" in roles and all(row["net_amount"] is not None for row in model.rows) and model.amount_basis != "uncertain") if model.net_mode == "separate" else model.revenue_valid
    if "amount" in roles and any(row["amount"] is None for row in model.rows):
        model.warnings.append("بعضی مبالغ فروش خالی یا نامعتبر هستند؛ مجموع فروش قابل اتکا نیست.")
    if model.amount_basis == "invoice":
        if not model.invoice_valid or any(len({row["amount"] for row in group}) != 1 for group in groups.values()):
            model.revenue_valid = False
            model.warnings.append("مبلغ فاکتور در سطرهای تکراری یکسان نیست یا شناسه معتبر ندارد.")
        if model.net_mode == "separate" and (not model.invoice_valid or any(len({row["net_amount"] for row in group}) != 1 for group in groups.values())):
            model.net_valid = False
        if model.net_mode == "completed" and any(len({row["status"] for row in group}) != 1 for group in groups.values()):
            model.net_mode = "none"
            model.warnings.append("وضعیت سطرهای یک فاکتور متفاوت است؛ درآمد خالص فاکتوری قابل محاسبه نیست.")
    if model.net_mode == "completed" and ("status" not in roles or any(not row["status"] for row in model.rows)):
        model.net_mode = "none"
        model.warnings.append("وضعیت بعضی سفارش‌ها مشخص نیست؛ درآمد خالص قابل محاسبه نیست.")
    model.customer_valid = bool("customer" in roles and all(
        row["customer"] for row in model.rows
        if model.net_mode != "completed" or row["status"].casefold() == model.net_status
    ))
    model.cost_basis = config.cost_mode
    if model.cost_basis == "auto":
        if roles.get("cost") == "unit_cost" or any(row["joined_unit_cost"] is not None for row in model.rows):
            model.cost_basis = "cogs_unit" if cost_rule or roles.get("cost") == "unit_cost" else "recorded_unit"
        elif roles.get("cost") in ("cogs", "total_cost", "بهای_تمام_شده"):
            model.cost_basis = "cogs_total" if roles.get("cost") != "total_cost" else "recorded"
        else:
            model.cost_basis = "recorded"
    for row in model.rows:
        cost = row["cost"] if "cost" in roles else row["joined_unit_cost"]
        if model.cost_basis in ("cogs_unit", "recorded_unit"):
            row["cost_total"] = cost * row["quantity"] if cost is not None and row["quantity"] is not None else None
        else:
            row["cost_total"] = cost
    model.cost_valid = bool(model.rows and all(row["cost_total"] is not None for row in model.rows))
    if model.cost_basis not in ("cogs_unit", "recorded_unit") and model.amount_basis == "uncertain":
        model.cost_valid = False
    if model.amount_basis == "invoice" and model.cost_basis not in ("cogs_unit", "recorded_unit"):
        if not model.invoice_valid or any(len({row["cost_total"] for row in group}) != 1 for group in groups.values()):
            model.cost_valid = False
    compatible_units = model.net_unit == model.cost_unit and (model.net_unit != "unspecified" or cost_rule)
    model.cogs_valid = model.cost_valid and model.cost_basis in ("cogs_total", "cogs_unit") and compatible_units
    expense_unit = fact.unit(roles.get("operating_expense"), config.legacy_currency)
    if expense_unit == "toman":
        expense_unit = "rial"
    model.expense_valid = bool(config.all_expenses_confirmed and compatible_units and (model.cost_basis == "all_expenses" and model.cost_valid or model.cogs_valid and "operating_expense" in roles and expense_unit == model.net_unit and all(row["operating_expense"] is not None for row in model.rows) and not repeated))
    if model.cost_valid and not compatible_units and model.revenue_valid:
        model.warnings.append("واحد هزینه و مبلغ فروش یکسان یا تأییدشده نیست؛ سود محاسبه نمی‌شود.")
    return model
