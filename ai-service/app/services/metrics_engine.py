"""Deterministic metrics shared by dashboards and future analytical clients."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
import hashlib
import heapq
from statistics import median
from zoneinfo import ZoneInfo

import jdatetime

from app.database import get_connection, normalize_workspace_id
from app.text_normalization import normalize_search_text
from app.services.semantic_layer import (
    MetricsError, SemanticModel, NET_AMOUNT_NAMES, build_model, load_catalog, load_settings,
)


@dataclass(frozen=True)
class Metric:
    label: str
    description: str
    family: str


METRICS = {
    "total_sales": Metric("فروش ثبت‌شده", "مجموع مبلغ فروش ثبت‌شده، شامل همه وضعیت‌های موجود.", "money"),
    "net_revenue": Metric("درآمد خالص", "مبلغ درآمد طبق تعریف تأییدشده و وضعیت معتبر سفارش‌ها.", "net_money"),
    "order_count": Metric("تعداد سفارش", "تعداد شناسه‌های یکتای فاکتور یا سفارش در بازه.", "count"),
    "average_order_value": Metric("میانگین ارزش سفارش", "فروش ثبت‌شده تقسیم بر تعداد سفارش‌های یکتا در همان بازه.", "money"),
    "total_cost": Metric("کل هزینه ثبت‌شده", "مجموع هزینه بر اساس تعریف و واحد منبع.", "cost"),
    "gross_profit": Metric("سود ناخالص", "درآمد خالص منهای بهای تمام‌شده فروش مرتبط.", "net_money"),
    "gross_margin": Metric("حاشیه سود ناخالص", "سود ناخالص تقسیم بر درآمد خالص مثبت، به درصد.", "percent"),
    "net_profit": Metric("سود خالص", "درآمد خالص منهای همه هزینه‌های مستقیم و غیرمستقیم تأییدشده.", "net_money"),
    "unique_customers": Metric("مشتریان یکتا", "تعداد شناسه‌های یکتای مشتری در بازه.", "count"),
    "new_customers": Metric("مشتریان جدید", "مشتریانی که اولین خرید مشاهده‌شده آن‌ها در همین بازه است.", "count"),
    "returning_customers": Metric("مشتریان بازگشتی", "مشتریانی که در داده تاریخی پیش از شروع بازه نیز خرید داشته‌اند.", "count"),
    "products_sold": Metric("تعداد کالای فروخته‌شده", "مجموع تعداد ثبت‌شده کالا در سطرهای فروش.", "quantity"),
    "purchase_frequency": Metric("میانگین خرید مشتری", "تعداد سفارش یکتای مشتریان تقسیم بر تعداد مشتری یکتا.", "count"),
}
ENGLISH_METRIC_LABELS = {
    "total_sales": "Recorded sales", "net_revenue": "Net revenue",
    "order_count": "Order count", "average_order_value": "Average order value",
    "total_cost": "Total recorded cost", "gross_profit": "Gross profit",
    "gross_margin": "Gross margin", "net_profit": "Net profit",
    "unique_customers": "Unique customers", "new_customers": "New customers",
    "returning_customers": "Returning customers", "products_sold": "Units sold",
    "purchase_frequency": "Purchase frequency",
}
ENGLISH_METRIC_DESCRIPTIONS = {
    "total_sales": "Sum of recorded sales amounts across all statuses.",
    "net_revenue": "Revenue according to confirmed definitions and eligible order status.",
    "order_count": "Distinct invoice or order IDs in the period.",
    "average_order_value": "Recorded sales divided by unique orders in the same period.",
    "total_cost": "Total costs according to source definition and unit.",
    "gross_profit": "Net revenue less related cost of goods sold.",
    "gross_margin": "Gross profit divided by positive net revenue, as a percentage.",
    "net_profit": "Net revenue less all confirmed direct and indirect expenses.",
    "unique_customers": "Distinct customer IDs in the period.",
    "new_customers": "Customers whose first observed purchase falls in this period.",
    "returning_customers": "Customers with an observed purchase before this period.",
    "products_sold": "Total recorded quantity in sales rows.",
    "purchase_frequency": "Unique customer orders divided by unique customers.",
}

PAGE_METRICS = {
    "overview": ("total_sales", "net_revenue", "order_count", "gross_profit", "unique_customers", "average_order_value", "products_sold", "total_cost", "gross_margin", "net_profit"),
    "sales": ("total_sales", "net_revenue", "order_count", "average_order_value", "products_sold"),
    "finance": ("net_revenue", "total_sales", "total_cost", "gross_profit", "gross_margin", "net_profit"),
    "customers": ("unique_customers", "new_customers", "returning_customers", "purchase_frequency", "order_count"),
    "products": ("products_sold", "total_sales", "net_revenue", "order_count"),
}
DIMENSIONS = {"product": "محصول", "category": "دسته کالا", "branch": "شعبه / منطقه", "customer": "مشتری"}


def tehran_today() -> date:
    return datetime.now(ZoneInfo("Asia/Tehran")).date()


def parse_range_date(value: str, calendar: str) -> date:
    from app.services.data_quality import parse_date
    try:
        return date.fromisoformat(parse_date(value, calendar))
    except (ValueError, OverflowError) as exc:
        raise MetricsError("تاریخ بازه معتبر نیست. تاریخ را به شکل سال/ماه/روز وارد کنید.") from exc


def jalali_label(value: date | None) -> str | None:
    return jdatetime.date.fromgregorian(date=value).strftime("%Y/%m/%d") if value else None


def json_number(value: Decimal | int | None):
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if value == value.to_integral_value():
        return int(value)
    with localcontext() as context:
        context.prec = max(28, value.adjusted() + 6)
        return float(value.quantize(Decimal("0.0001")))


def _sum(rows: list[dict], field: str, basis: str = "line") -> Decimal | None:
    if not rows:
        return Decimal(0)
    if any(row.get(field) is None for row in rows):
        return None
    if basis == "invoice":
        if any(not row.get("invoice") for row in rows):
            return None
        by_invoice = {}
        for row in rows:
            by_invoice[row["invoice"]] = row[field]
        return sum(by_invoice.values(), Decimal(0))
    return sum((row[field] for row in rows), Decimal(0))


def _distinct(rows: list[dict], field: str) -> int | None:
    return len({row[field] for row in rows}) if rows and all(row.get(field) for row in rows) else None


def _ratio(numerator, denominator, multiplier=1) -> Decimal | None:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return Decimal(numerator) * multiplier / Decimal(denominator)


def purchase_rows(model: SemanticModel, rows: list[dict]) -> list[dict]:
    """Apply the confirmed completed-order definition to purchase activity."""
    if model.net_mode == "completed":
        return [row for row in rows if row["status"] and row["status"].casefold() == model.net_status]
    return rows


def _first_seen(model: SemanticModel) -> dict[str, date]:
    result = {}
    rows = purchase_rows(model, model.rows)
    if not model.dates_valid or any(not row["customer"] for row in rows):
        return result
    for row in rows:
        customer, when = row["customer"], row["date"]
        if customer not in result or when < result[customer]:
            result[customer] = when
    return result


def calculate_metrics(model: SemanticModel, rows: list[dict], start: date | None = None, first_seen: dict | None = None, dimension: str | None = None) -> dict:
    """All metrics come from this one pure calculation, including charts and groups."""
    values = dict.fromkeys(METRICS)
    if not rows:
        return values
    amount_ok = model.revenue_valid and not (model.amount_basis == "invoice" and dimension in model.blocked_dimensions)
    eligible = rows if model.net_mode in ("already_net", "separate") else [row for row in rows if row["status"] and row["status"].casefold() == model.net_status] if model.net_mode == "completed" else []
    if amount_ok:
        if model.net_mode != "already_net" and model.roles.get("amount") not in NET_AMOUNT_NAMES:
            values["total_sales"] = _sum(rows, "amount", model.amount_basis)
        if model.net_mode in ("already_net", "completed"):
            values["net_revenue"] = _sum(eligible, "amount", model.amount_basis)
    if model.net_mode == "separate" and model.net_valid and not (model.amount_basis == "invoice" and dimension in model.blocked_dimensions):
        values["net_revenue"] = _sum(rows, "net_amount", model.amount_basis)
    if model.invoice_valid:
        values["order_count"] = _distinct(rows, "invoice")
    values["average_order_value"] = _ratio(values["total_sales"], values["order_count"])
    # Unit costs are per line even when the invoice amount is repeated.
    cost_grain = "line" if model.cost_basis in ("cogs_unit", "recorded_unit") else model.amount_basis
    if model.cost_valid and not (cost_grain == "invoice" and dimension in model.blocked_dimensions):
        values["total_cost"] = _sum(rows, "cost_total", cost_grain)
        if model.cogs_valid and values["net_revenue"] is not None:
            cogs = _sum(eligible, "cost_total", cost_grain)
            values["gross_profit"] = values["net_revenue"] - cogs
            values["gross_margin"] = _ratio(values["gross_profit"], values["net_revenue"], 100)
        if model.expense_valid and values["net_revenue"] is not None:
            if model.cost_basis == "all_expenses":
                values["net_profit"] = values["net_revenue"] - values["total_cost"]
            elif values["gross_profit"] is not None:
                values["net_profit"] = values["gross_profit"] - _sum(rows, "operating_expense")
    purchases = purchase_rows(model, rows)
    values["unique_customers"] = (_distinct(purchases, "customer") if purchases else 0) if model.customer_valid else None
    purchase_count = (_distinct(purchases, "invoice") if purchases else 0) if model.invoice_valid else None
    values["purchase_frequency"] = _ratio(purchase_count, values["unique_customers"]) if "customer" not in model.blocked_dimensions else None
    values["products_sold"] = _sum(purchases, "quantity") if "quantity" in model.roles else None
    if first_seen and start and model.history_start and model.history_start <= start - timedelta(days=30) and values["unique_customers"] is not None:
        customers = {row["customer"] for row in purchases}
        new = sum(first_seen[customer] >= start for customer in customers)
        values["new_customers"] = new
        values["returning_customers"] = len(customers) - new
    return values


def _period(model: SemanticModel, start: str | None, end: str | None, calendar: str, today: date, preset: str | None = None) -> dict:
    if not model.dates_valid:
        if start or end:
            raise MetricsError("تاریخ معتبر برای انتخاب بازه وجود ندارد.")
        return {"start": None, "end": None, "requested_end": None, "previous_start": None, "previous_end": None, "incomplete": False, "comparison_available": False, "coverage_start": None, "coverage_end": None}
    low, high = min(row["date"] for row in model.rows), max(row["date"] for row in model.rows)
    if bool(start) != bool(end) or preset and (start or end):
        raise MetricsError("تاریخ شروع و پایان را با هم وارد کنید.")
    requested_end = parse_range_date(end, calendar) if end else min(high, today)
    if preset == "month":
        current_month = jdatetime.date.fromgregorian(date=today)
        begin = jdatetime.date(current_month.year, current_month.month, 1).togregorian()
        next_month = jdatetime.date(current_month.year + int(current_month.month == 12), 1 if current_month.month == 12 else current_month.month + 1, 1)
        requested_end = next_month.togregorian() - timedelta(days=1)
    elif preset == "all":
        begin = low
    elif preset in ("7", "30", "90"):
        begin = requested_end - timedelta(days=int(preset) - 1)
    elif preset:
        raise MetricsError("بازه زمانی انتخاب شده معتبر نیست.")
    else:
        begin = parse_range_date(start, calendar) if start else requested_end - timedelta(days=29)
    finish = min(requested_end, today)
    if finish < begin or (requested_end - begin).days > 3660:
        raise MetricsError("بازه زمانی نامعتبر یا بیش از ده سال است.")
    # The latest observed date is a conservative reporting watermark. Compare
    # equal elapsed days only, and never imply that unobserved days were zero.
    if high >= begin:
        finish = min(finish, high)
    elapsed = (finish - begin).days + 1
    previous_start = begin - timedelta(days=(requested_end - begin).days + 1)
    previous_end = previous_start + timedelta(days=elapsed - 1)
    # Full Jalali calendar-month selections compare against the preceding
    # calendar month, using the same elapsed days when the month is incomplete.
    jalali_start, jalali_end = jdatetime.date.fromgregorian(date=begin), jdatetime.date.fromgregorian(date=requested_end)
    if jalali_start.day == 1 and (jalali_start.year, jalali_start.month) == (jalali_end.year, jalali_end.month) and (jalali_end + timedelta(days=1)).day == 1:
        prior_month = jdatetime.date.fromgregorian(date=begin - timedelta(days=1))
        previous_start = jdatetime.date(prior_month.year, prior_month.month, 1).togregorian()
        previous_end = min(begin - timedelta(days=1), previous_start + timedelta(days=elapsed - 1))
    equal_elapsed = (previous_end - previous_start).days + 1 == elapsed
    return {"start": begin, "end": finish, "requested_end": requested_end, "previous_start": previous_start, "previous_end": previous_end, "coverage_incomplete": begin < low, "preset": preset or ("30" if not start else None),
            "incomplete": finish < requested_end, "comparison_available": low <= previous_start and high >= previous_end and elapsed > 0 and equal_elapsed,
            "coverage_start": low, "coverage_end": high}


def _period_json(period: dict) -> dict:
    result = {}
    for key, value in period.items():
        result[key] = value.isoformat() if isinstance(value, date) else value
        if key in ("start", "end", "requested_end", "previous_start", "previous_end", "coverage_start", "coverage_end"):
            result[key + "_jalali"] = jalali_label(value)
    return result


def _window(rows, start: date | None, end: date | None) -> list[dict]:
    if start is None:
        return rows
    return [row for row in rows if row["date"] and start <= row["date"] <= end]


def _unit(model: SemanticModel, metric: Metric) -> str:
    return model.amount_unit if metric.family == "money" else model.net_unit if metric.family == "net_money" else model.cost_unit if metric.family == "cost" else metric.family


def _comparison(current, previous) -> tuple:
    if current is None or previous is None:
        return None, None
    delta = Decimal(current) - Decimal(previous)
    # A percentage from zero or negative base is usually misleading.
    return json_number(delta), json_number(_ratio(delta, previous, 100))


def _metric_output(model, current, previous, capabilities) -> list[dict]:
    result = []
    for key, metric in METRICS.items():
        value, prior = current[key], previous[key]
        delta, percentage = _comparison(value, prior)
        if metric.family == "percent":
            percentage = None  # margins compare in percentage points
        enabled = value is not None or capabilities[key] is not None
        reason = None if value is not None else "در این بازه داده کافی وجود ندارد." if enabled else "ستون‌ها یا تعریف معتبر برای محاسبه این شاخص کافی نیست."
        label, description, label_en = metric.label, metric.description, ENGLISH_METRIC_LABELS[key]
        description_en = ENGLISH_METRIC_DESCRIPTIONS[key]
        if key == "products_sold":
            if model.net_mode == "completed":
                description = "مجموع تعداد کالا در سفارش‌های تکمیل‌شده."
                description_en = "Total quantity in completed orders."
            else:
                label = "تعداد کالای ثبت‌شده"
                label_en = "Recorded units"
        if key in ("unique_customers", "new_customers", "returning_customers", "purchase_frequency") and model.net_mode == "completed":
            description += " فقط سفارش‌های تکمیل‌شده."
            description_en += " Completed orders only."
        elif key == "new_customers" and model.net_mode == "none":
            label = "مشتریان تازه ثبت‌شده"
            label_en = "Newly recorded customers"
            description = "مشتریانی که اولین سفارش ثبت‌شده آن‌ها در همین بازه است."
            description_en = "Customers whose first recorded order falls in this period."
        elif key == "returning_customers" and model.net_mode == "none":
            description = "مشتریانی که قبل از شروع بازه نیز سفارش ثبت‌شده داشته‌اند."
            description_en = "Customers with recorded orders before this period."
        reason_en = None if value is not None else "Not enough data in this period." if enabled else "Required columns or a validated definition are missing."
        result.append({"id": key, "label": label, "label_en": label_en, "description": description, "description_en": description_en, "unit": _unit(model, metric), "available": enabled, "value": json_number(value), "previous": json_number(prior), "change": delta, "change_percent": percentage, "reason": reason, "reason_en": reason_en})
    return result


def _series(model, rows, prior_rows, period, first_seen, dimension) -> dict:
    if not period["start"]:
        return {"grain": None, "points": []}
    start, end = period["start"], period["end"]
    length = (end - start).days + 1
    step = 1 if length <= 45 else 7 if length <= 180 else 30
    grouped = defaultdict(list)
    previous_grouped = defaultdict(list)
    for row in rows:
        grouped[(row["date"] - start).days // step].append(row)
    for row in prior_rows:
        previous_grouped[(row["date"] - period["previous_start"]).days // step].append(row)
    points = []
    for offset in range(0, length, step):
        bucket_start = start + timedelta(days=offset)
        bucket_end = min(end, bucket_start + timedelta(days=step - 1))
        previous_start = period["previous_start"] + timedelta(days=offset)
        values = calculate_metrics(model, grouped[offset // step], bucket_start, first_seen, dimension)
        previous = calculate_metrics(model, previous_grouped[offset // step], previous_start, first_seen, dimension)
        points.append({"date": bucket_start.isoformat(), "end": bucket_end.isoformat(), "label": jalali_label(bucket_start), "previous_date": previous_start.isoformat(), "previous_label": jalali_label(previous_start),
                       "values": {key: json_number(value) for key, value in values.items()}, "previous": {key: json_number(value) for key, value in previous.items()}})
    return {"grain": "day" if step == 1 else "week" if step == 7 else "30_days", "points": points}


def filter_token(workspace: str, dimension: str, key: str) -> str:
    # Opaque URL-safe keys avoid sending customer/product names in access logs.
    return hashlib.sha256(f"{workspace}\0{dimension}\0{key}".encode()).hexdigest()


def _breakdowns(workspace, model, rows, previous_rows, period, first_seen, filter_dimension, requested_metric=None, rank_search=None, rank_dimension=None) -> dict:
    breakdowns = {}
    search_term = normalize_search_text(rank_search) if rank_search else ""
    for dimension, label in DIMENSIONS.items():
        if rank_dimension and rank_dimension != dimension:
            continue
        if not rows or not all(row.get(dimension) for row in rows):
            continue
        groups = defaultdict(list)
        previous_groups = defaultdict(list)
        for row in rows:
            groups[row[dimension]].append(row)
        for row in previous_rows:
            if row.get(dimension):
                previous_groups[row[dimension]].append(row)
        # If a filter already slices repeated invoice amounts, do not restore
        # those amounts by grouping on an unrelated dimension.
        blocked = filter_dimension if filter_dimension in model.blocked_dimensions else dimension
        overall = calculate_metrics(model, rows, period["start"], first_seen, blocked)
        rank_metric = requested_metric if requested_metric and overall[requested_metric] is not None else next((key for key in ("net_revenue", "total_sales", "products_sold", "order_count", "unique_customers") if overall[key] is not None), None)
        if rank_metric is None:
            continue
        # Rank with compact (value, key) pairs. Only materialize the full metric
        # and comparison payload for the bounded visible groups.
        ranking = []
        for key, group in groups.items():
            if search_term and search_term not in normalize_search_text(f"{group[0].get(dimension + '_label') or key} {key}"):
                continue
            rank = calculate_metrics(model, group, period["start"], first_seen, blocked)[rank_metric]
            if rank is not None:
                ranking.append((rank, key))
        top = heapq.nlargest(100, ranking)
        bottom = heapq.nsmallest(20, ranking) if len(ranking) > 100 else []
        # Preserve groups observed only in the comparison period. Their current
        # activity is unknown, rather than a fabricated zero.
        prior_only = [(calculate_metrics(model, group, period["previous_start"], first_seen, blocked)[rank_metric], key)
                      for key, group in previous_groups.items() if key not in groups and (not search_term or search_term in normalize_search_text(f"{group[0].get(dimension + '_label') or key} {key}"))]
        prior_top = heapq.nlargest(20, ((rank, key) for rank, key in prior_only if rank is not None))
        wanted = list(dict.fromkeys(key for _, key in top + list(reversed(bottom)) + prior_top))
        entries = []
        for key in wanted:
            group = groups.get(key, [])
            values = calculate_metrics(model, group, period["start"], first_seen, blocked)
            prior = calculate_metrics(model, previous_groups.get(key, []), period["previous_start"], first_seen, blocked)
            display = (group or previous_groups[key])[0].get(dimension + "_label") or key
            revenue_key = "net_revenue" if overall["net_revenue"] is not None else "total_sales"
            delta, change = _comparison(values[revenue_key], prior[revenue_key])
            entries.append({"key": filter_token(workspace, dimension, key), "identifier": key, "label": display, "observed_current": bool(group), "values": {name: json_number(value) for name, value in values.items()}, "previous": {name: json_number(value) for name, value in prior.items()}, "revenue_metric": revenue_key, "change": delta, "change_percent": change})
        breakdowns[dimension] = {"label": label, "metric": rank_metric, "unit": _unit(model, METRICS[rank_metric]), "total_groups": len(groups.keys() | previous_groups.keys()), "rows": entries}
    return breakdowns


def source_status(conn, workspace: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(ZoneInfo("UTC"))
    rows = conn.execute("""SELECT s.id,s.dataset_id,s.name,s.kind,s.status,s.interval_minutes,s.last_success_at,s.next_sync_at,s.last_error,s.lease_until,s.revision,d.row_count,r.status AS run_status,r.rejected AS run_rejected
        FROM _meta_data_sources s LEFT JOIN _meta_datasets d ON d.id=s.dataset_id AND d.workspace_id=s.workspace_id
        LEFT JOIN _meta_sync_runs r ON r.id=(SELECT id FROM _meta_sync_runs WHERE workspace_id=s.workspace_id AND source_id=s.id ORDER BY id DESC LIMIT 1)
        WHERE s.workspace_id=? ORDER BY s.id""", (workspace,))
    sources = []
    for row in rows:
        item = dict(row)
        success = datetime.fromisoformat(item["last_success_at"]) if item["last_success_at"] else None
        running = bool(item["lease_until"] and datetime.fromisoformat(item["lease_until"]) > now)
        stale = bool(item["interval_minutes"] and (not success or now - success > timedelta(minutes=item["interval_minutes"])))
        partial = item["run_status"] == "success" and (item["run_rejected"] or 0) > 0 and item["last_error"]
        state = "disconnected" if item["status"] == "disconnected" else "syncing" if running else "failed" if item["last_error"] and not partial else "stale" if stale else "quality" if partial else "scheduled" if item["interval_minutes"] else "manual"
        sources.append({key: item[key] for key in ("id", "dataset_id", "name", "kind", "last_success_at", "next_sync_at", "last_error", "row_count", "revision", "interval_minutes")} | {"state": state, "stale": stale, "running": running})
    last = max((item["last_success_at"] for item in sources if item["last_success_at"]), default=None)
    documents = conn.execute("SELECT count(*),max(id) FROM _meta_kb_documents WHERE workspace_id=?", (workspace,)).fetchone()
    configured = conn.execute("SELECT updated_at FROM _meta_dashboard_settings WHERE workspace_id=?", (workspace,)).fetchone()
    return {"sources": sources, "last_success_at": last, "attention_count": sum(item["state"] in ("failed", "stale", "quality") for item in sources),
            "semantic_revision": [documents[0], documents[1], configured[0] if configured else None]}


def _historical_insight(model, metrics, current_rows, filtered_rows, period, first_seen, dimension) -> dict | None:
    if not period["start"] or len(current_rows) < 3:
        return None
    metric = next((item for key in ("net_revenue", "total_sales", "order_count") for item in metrics if item["id"] == key and item["value"] is not None), None)
    if metric is None:
        return None
    days = (period["end"] - period["start"]).days + 1
    baseline = []
    for offset in range(1, 4):
        start = period["start"] - timedelta(days=offset * days)
        end = start + timedelta(days=days - 1)
        if period["coverage_start"] > start:
            return None
        rows = _window(filtered_rows, start, end)
        if len(rows) < 3:
            return None
        value = calculate_metrics(model, rows, start, first_seen, dimension)[metric["id"]]
        if value is None:
            return None
        baseline.append(value)
    reference = median(baseline)
    if reference <= 0:
        return None
    current = calculate_metrics(model, current_rows, period["start"], first_seen, dimension)[metric["id"]]
    difference = _ratio(Decimal(current) - Decimal(reference), reference, 100)
    if abs(difference) < 30:
        return None
    return {"kind": "historical_change", "label": metric["label"], "percent": json_number(difference), "metric_id": metric["id"], "periods": 3}


def _insights(metrics, breakdowns, status, current_rows, previous_rows, historical=None) -> list[dict]:
    insights = []
    if len(current_rows) >= 3 and len(previous_rows) >= 3:
        changes = sorted((item for item in metrics if item["id"] in ("total_sales", "net_revenue", "order_count", "gross_profit", "unique_customers") and item["change_percent"] is not None and abs(item["change_percent"]) >= 10), key=lambda item: abs(item["change_percent"]), reverse=True)
        for item in changes[:2]:
            insights.append({"kind": "increase" if item["change_percent"] > 0 else "decrease", "label": item["label"], "percent": item["change_percent"], "metric_id": item["id"]})
    products = breakdowns.get("product", {}).get("rows", [])
    drops = [item for item in products if item["change_percent"] is not None and item["change_percent"] <= -25 and (item["previous"]["order_count"] or 0) >= 3]
    if drops:
        worst = min(drops, key=lambda item: item["change_percent"])
        insights.append({"kind": "product_decline", "label": worst["label"], "percent": worst["change_percent"], "metric_id": worst["revenue_metric"]})
    inactive = [item for item in products if not item["observed_current"] and (item["previous"]["order_count"] or 0) >= 3]
    if inactive:
        largest = max(inactive, key=lambda item: item["previous"].get(item["revenue_metric"]) or 0)
        insights.append({"kind": "product_no_activity", "label": largest["label"]})
    if historical and not any(item.get("metric_id") == historical["metric_id"] for item in insights):
        insights.append(historical)
    for item in status["sources"]:
        if item["state"] in ("failed", "stale", "quality"):
            insights.append({"kind": item["state"], "label": item["name"]})
    return insights[:5]


def dashboard(workspace: str, start: str | None = None, end: str | None = None, calendar: str = "gregorian", dimension: str | None = None, value: str | None = None, today: date | None = None, include_details: bool = True, preset: str | None = None, rank_metric: str | None = None, rank_search: str | None = None, rank_dimension: str | None = None) -> dict:
    ws = normalize_workspace_id(workspace)
    if calendar not in ("jalali", "gregorian") or bool(dimension) != bool(value) or dimension and dimension not in DIMENSIONS:
        raise MetricsError("فیلتر یا نوع تقویم معتبر نیست.")
    if rank_metric is not None and rank_metric not in METRICS:
        raise MetricsError("فیلتر یا نوع تقویم معتبر نیست.")
    conn = get_connection(True)
    try:
        conn.execute("BEGIN")  # one consistent SQLite read snapshot across all tables
        catalog = load_catalog(conn, ws)
        config = load_settings(conn, ws)
        model = build_model(conn, ws, catalog, config)
        status = source_status(conn, ws)
        workspace_row = conn.execute("SELECT name FROM _meta_workspaces WHERE id=?", (ws,)).fetchone()
    finally:
        conn.close()
    if model.fact is None and (start or end or dimension):
        raise MetricsError("ابتدا منبع اصلی داده را مشخص کنید.")
    period = _period(model, start, end, calendar, today or tehran_today(), preset)
    selected_key = None
    filter_label = None
    if dimension:
        for row in model.rows:
            key = row.get(dimension)
            if key and filter_token(ws, dimension, key) == value:
                selected_key = key
                filter_label = row.get(dimension + "_label") or key
                break
        if selected_key is None:
            raise MetricsError("مقدار فیلتر در منبع داده وجود ندارد.")
    filtered_rows = [row for row in model.rows if not dimension or row.get(dimension) == selected_key]
    rows = _window(filtered_rows, period["start"], period["end"])
    previous_rows = _window(filtered_rows, period["previous_start"], period["previous_end"]) if period["comparison_available"] else []
    first_seen = _first_seen(model)
    current = calculate_metrics(model, rows, period["start"], first_seen, dimension)
    previous = calculate_metrics(model, previous_rows, period["previous_start"], first_seen, dimension)
    capabilities = calculate_metrics(model, model.rows, period["start"], first_seen)
    items = _metric_output(model, current, previous, capabilities)
    breakdowns = _breakdowns(ws, model, rows, previous_rows, period, first_seen, dimension, rank_metric, rank_search, rank_dimension) if include_details else {}
    available = {item["id"] for item in items if item["available"]}
    page_config = {page: [key for key in keys if key in available] for page, keys in PAGE_METRICS.items()}
    # Count-only data should not enable unrelated financial or product pages.
    page_config["finance"] = page_config["finance"] if available & {"net_revenue", "total_cost", "gross_profit", "net_profit"} else []
    page_config["customers"] = page_config["customers"] if "unique_customers" in available else []
    valid_products = bool(model.rows and "product" in model.roles and all(row["product"] for row in model.rows))
    page_config["products"] = page_config["products"] if "products_sold" in available or (valid_products and available & {"total_sales", "net_revenue", "order_count"}) else []
    return {"workspace_id": ws, "workspace_name": workspace_row["name"] if workspace_row else ws, "dataset": {"id": model.fact.id, "name": model.fact.name, "row_count": model.fact.row_count, "granularity": model.row_grain, "amount_grain": model.amount_basis, "roles": model.roles} if model.fact else None,
            "datasets": [{"id": dataset.id, "name": dataset.name, "row_count": dataset.row_count, "columns": [{"name": name, "label": column.get("original_name") or name, "type": column["sqlite_type"]} for name, column in dataset.columns.items()]} for dataset in catalog],
            "config": config.model_dump(), "relationships": model.relationships, "warnings": model.warnings, "period": _period_json(period), "filter": {"dimension": dimension, "value": value, "label": filter_label} if dimension else None,
            "metrics": items, "pages": page_config, "series": _series(model, rows, previous_rows, period, first_seen, dimension) if include_details and rank_search is None else {"grain": None, "points": []}, "breakdowns": breakdowns, "status": status, "insights": _insights(items, breakdowns, status, rows, previous_rows, _historical_insight(model, items, rows, filtered_rows, period, first_seen, dimension)) if include_details and rank_search is None else []}
