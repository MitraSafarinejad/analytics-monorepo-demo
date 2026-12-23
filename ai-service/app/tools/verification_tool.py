from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from typing import Any
from app.services.metrics_engine import METRICS, ENGLISH_METRIC_LABELS


_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٬٫٪−يك\u200c",
    "01234567890123456789,.%-یک ",
)
NUMBER_PATTERN = re.compile(
    r"(?<!\w)(?P<number>[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:e[+-]?\d{1,3})?)"
    r"(?:\s*(?P<unit>%|percent\b|درصد\b|thousand\b|million\b|billion\b|هزار\b|میلیون\b|میلیارد\b|[kmb]\b))?"
    r"(?![\w\d])",
    re.IGNORECASE,
)
DATE_PATTERN = re.compile(r"(?<!\d)\d{4}[-/](?:0[1-9]|1[0-2])(?:[-/](?:0[1-9]|[12]\d|3[01]))?(?!\d)")
CLAUSE_PATTERN = re.compile(r"[;،\n]|,(?!\d)|\.(?!\d)|\b(?:and|but|while|و)\b", re.IGNORECASE)
_SUFFIX_MULTIPLIER = {
    "k": 1000, "thousand": 1000, "هزار": 1000,
    "m": 1000000, "million": 1000000, "میلیون": 1000000,
    "b": 1000000000, "billion": 1000000000, "میلیارد": 1000000000,
}
_PERCENT_UNITS = {"%", "percent", "درصد"}
_METRIC_ALIASES = {
    "revenue": ("revenue", "sales", "درآمد", "فروش"),
    "profit": ("profit", "سود"),
    "margin": ("margin", "حاشیه سود", "حاشیه"),
    "growth": ("growth", "رشد"),
    "order": ("order", "orders", "سفارش", "سفارش ها", "سفارشات"),
    "customer": ("customer", "customers", "مشتری", "مشتریان"),
    "quantity": ("quantity", "units", "تعداد", "مقدار"),
    "amount": ("amount", "value", "مبلغ", "ارزش"),
    "month": ("month", "months", "ماه"),
    "target": ("target", "threshold", "هدف", "آستانه"),
}
_CONTEXT_STOPWORDS = {
    "the", "is", "are", "was", "were", "of", "to", "for", "in", "a", "an",
    "percent", "thousand", "million", "billion", "k", "m", "b",
    "عدد", "است", "در", "به", "از", "را", "با", "برای", "که", "درصد", "هزار", "میلیون", "میلیارد",
}
_STAT_WORDS = {
    "sum": r"\b(?:total|sum|overall|مجموع|کل|جمع)\b",
    "avg": r"\b(?:average|mean|avg|میانگین|متوسط)\b",
}


def _normalize(text: str) -> str:
    return text.translate(_TRANSLATION).lower()


def _dates(text: str) -> set[str]:
    return {m.group().replace("/", "-") for m in DATE_PATTERN.finditer(_normalize(text))}


@dataclass(frozen=True)
class NumericClaim:
    value: Decimal
    tolerance: Decimal
    percent: bool
    start: int
    end: int
    text: str


def _parse_numeric_claims(text: str) -> list[NumericClaim]:
    # A full date is checked as a date rather than as unrelated numeric values.
    masked = DATE_PATTERN.sub(lambda m: " " * len(m.group()), text)
    claims = []
    for match in NUMBER_PATTERN.finditer(masked):
        try:
            raw = Decimal(match.group("number").replace(",", ""))
            unit = (match.group("unit") or "").lower()
            multiplier = Decimal(_SUFFIX_MULTIPLIER.get(unit, 1))
            tolerance = Decimal("0.5").scaleb(raw.as_tuple().exponent) * multiplier
            claims.append(NumericClaim(raw * multiplier, tolerance, unit in _PERCENT_UNITS,
                                       match.start(), match.end(), match.group().strip()))
        except InvalidOperation:
            continue
    return claims


@dataclass(frozen=True)
class NumericEvidence:
    column: str
    value: Decimal
    dates: frozenset[str] = frozenset()
    statistic: str | None = None
    unit: str | None = None


def _extract_sql_evidence(results: list[dict[str, Any]]) -> tuple[list[NumericEvidence], set[str], set[str]]:
    evidence: list[NumericEvidence] = []
    dates: set[str] = set()
    columns: set[str] = set()
    for result in results:
        metric_units = {metric["id"]: metric.get("unit") for metric in result.get("metrics", []) if "id" in metric}
        if result.get("source") == "deterministic_metrics_engine":
            period_dates = frozenset(date for value in result.get("period", {}).values() if isinstance(value, str) for date in _dates(value))
            dates.update(period_dates)
            for metric in result.get("metrics", []):
                metric_id = metric["id"]
                for field, column, unit in (("value", metric_id, metric.get("unit")),
                                            ("display_value", metric_id + "_toman", metric.get("display_unit")),
                                            ("previous", f"previous_{metric_id}", metric.get("unit")),
                                            ("display_previous", f"previous_{metric_id}_toman", metric.get("display_unit")),
                                            ("change_percent", f"change_percent_{metric_id}", "percent")):
                    value = metric.get(field)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        columns.add(column)
                        evidence.append(NumericEvidence(column, Decimal(str(value)), period_dates, unit=unit))
        for row in result.get("rows", []):
            row_dates = frozenset(date for value in row.values() if isinstance(value, str) for date in _dates(value))
            dates.update(row_dates)
            for column, value in row.items():
                if value is None or isinstance(value, (int, float)) and not isinstance(value, bool):
                    columns.add(column)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    number = Decimal(str(value))
                    if number.is_finite():
                        metric_id = column.removeprefix("previous_").removeprefix("change_percent_").removesuffix("_toman")
                        unit = metric_units.get(metric_id)
                        if unit and column.endswith("_toman"):
                            unit = "toman"
                        elif unit and column.startswith("change_percent_"):
                            unit = "percent"
                        evidence.append(NumericEvidence(column, number, row_dates, unit=unit))
        # Dates explicitly used in SQL filters can also establish the reporting period.
        for literal in re.findall(r"'([^']*)'", result.get("sql") or ""):
            dates.update(_dates(literal))
        if result.get("truncated") or result.get("result_limited"):
            continue
        for column, stats in result.get("numeric_summary", {}).items():
            for statistic in ("sum", "avg"):
                value = stats.get(statistic)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    number = Decimal(str(value))
                    if number.is_finite():
                        evidence.append(NumericEvidence(column, number, statistic=statistic))
    return evidence, dates, columns


def _column_labels(column: str) -> set[str]:
    base = column.removesuffix("_toman")
    previous = base.startswith("previous_")
    change = base.startswith("change_percent_")
    metric_id = base.removeprefix("previous_").removeprefix("change_percent_")
    if metric_id in METRICS:
        label = _normalize(METRICS[metric_id].label)
        english = metric_id.replace("_", " ")
        aliases = {english, label, ENGLISH_METRIC_LABELS[metric_id].lower()}
        if metric_id == "total_sales":
            aliases.update({"recorded sales", "sales", "فروش", "فروش ثبت شده", "مجموع فروش"})
        if metric_id == "net_revenue":
            aliases.update({"net revenue", "درآمد خالص", "فروش خالص"})
        if metric_id == "order_count":
            aliases.update({"orders", "order", "number of orders", "تعداد سفارش ها", "سفارش"})
        if metric_id == "products_sold":
            aliases.update({"recorded units", "units", "quantity", "تعداد کالای ثبت شده"})
        if metric_id == "new_customers":
            aliases.update({"newly recorded customers", "مشتریان تازه ثبت شده"})
        if previous:
            return {f"previous {alias}" for alias in aliases} | {f"{alias} دوره قبل" for alias in aliases}
        if change:
            return {f"change in {alias}" for alias in aliases} | {f"تغییر {alias}" for alias in aliases}
        return aliases
    words = re.findall(r"\w+", _normalize(column).replace("_", " "))
    labels = {" ".join(words)} if words else set()
    for word in words:
        singular = word.rstrip("s") if word in {"orders", "customers"} else word
        labels.update(_METRIC_ALIASES.get(singular, ()))
    if "revenue" in words and "net" in words:
        labels.update({"net revenue", "درآمد خالص", "فروش خالص"})
    if "revenue" in words and "gross" in words:
        labels.update({"gross revenue", "درآمد ناخالص", "فروش ناخالص"})
    if {"order", "orders"} & set(words):
        if "completed" in words:
            labels.update({"completed order", "completed orders", "سفارش تکمیل شده", "سفارش های تکمیل شده"})
        if {"count", "completed", "total"} & set(words):
            labels.update({"order count", "number of orders", "تعداد سفارش", "تعداد سفارش ها", "تعداد سفارشات"})
        if {"avg", "average", "mean"} & set(words):
            labels.update({"average order value", "میانگین ارزش سفارش", "میانگین مبلغ سفارش"})
    return labels


def _context_terms(text: str) -> set[str]:
    # Match shared metric terms across the two supported languages while
    # ignoring grammatical words that carry no evidence about a metric.
    words = set(re.findall(r"[^\W\d_]+", text)) - _CONTEXT_STOPWORDS
    for metric, aliases in _METRIC_ALIASES.items():
        if any(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text) for alias in aliases):
            words.add(metric)
    return words


def _nearest_columns(clause: str, claim: NumericClaim, columns: set[str]) -> set[str]:
    matches: list[tuple[int, int, int, int, str]] = []
    entity_labels = set(_METRIC_ALIASES["order"] + _METRIC_ALIASES["customer"] + _METRIC_ALIASES["month"])
    other_claims = _parse_numeric_claims(clause)
    for column in columns:
        for label in _column_labels(column):
            for match in re.finditer(rf"(?<!\w){re.escape(label)}(?!\w)", clause):
                distance = max(claim.start - match.end(), match.start() - claim.end, 0)
                if distance <= 60:
                    # A label on the far side of another number usually refers
                    # to that number (e.g. revenue $100 (20 completed orders)).
                    if match.end() <= claim.start:
                        intervening = sum(match.end() <= other.start and other.end <= claim.start for other in other_claims)
                    elif match.start() >= claim.end:
                        intervening = sum(claim.end <= other.start and other.end <= match.start() for other in other_claims)
                    else:
                        intervening = 0
                    matches.append((int(label in entity_labels), intervening, distance, -len(label), column))
    if not matches:
        return set()
    best = min(match[:-1] for match in matches)
    return {match[-1] for match in matches if match[:-1] == best}


def _date_matches(date: str, references: set[str] | frozenset[str]) -> bool:
    return any(date == ref or ref.startswith(date + "-") for ref in references)


def _matches_reporting_year(claim: NumericClaim, clause: str, dates: set[str]) -> bool:
    if claim.percent or not (1000 <= claim.value <= 2999) or claim.value != claim.value.to_integral_value():
        return False
    year = str(int(claim.value))
    context = clause[max(0, claim.start - 30):claim.start].rstrip(" *([:")
    date_context = re.search(
        r"\b(?:in|for|during|of|year|months?|january|february|march|april|may|june|july|august|september|october|november|december|سال|ماه|در)\s*$",
        context,
    )
    parenthetical_year = clause[max(0, claim.start - 1):claim.start] == "(" and re.search(r"\b(?:monthly|annual|yearly|ماهانه|سالانه)\b", clause)
    return bool(date_context or parenthetical_year) and any(date.startswith(year + "-") for date in dates)


def _mask_document_citations(text: str, passages: list[dict[str, Any]]) -> str:
    chunks_by_filename: dict[str, set[int]] = {}
    for passage in passages:
        if passage.get("source"):
            text = text.replace(_normalize(passage["source"]), " ")
        if passage.get("filename") and isinstance(passage.get("chunk_index"), int):
            chunks_by_filename.setdefault(_normalize(passage["filename"]), set()).add(passage["chunk_index"] + 1)
        for heading in re.findall(r"(?m)^\s*#+\s*(\d+\.\s+[^\n]+)", _normalize(passage.get("content", ""))):
            text = re.sub(rf"(?<!\w){re.escape(heading.strip())}(?!\w)", " ", text)

    pattern = re.compile(r"\b(?:chunks?|بخش|قطعه)\s+\d+(?:\s*(?:&|,|and|و)\s*\d+)*")

    def mask(match: re.Match) -> str:
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        line = text[line_start:line_end if line_end >= 0 else len(text)]
        known = {number for filename, numbers in chunks_by_filename.items() if filename in line for number in numbers}
        cited = {int(number) for number in re.findall(r"\d+", match.group())}
        return " " * len(match.group()) if cited <= known else match.group()

    return pattern.sub(mask, text)


def _matches_number(claim: NumericClaim, value: Decimal, percent_reference: bool | None = None) -> bool:
    if percent_reference is not None and claim.percent != percent_reference:
        return False
    if abs(claim.value - value) <= claim.tolerance:
        return True
    return claim.percent and percent_reference is not True and abs(claim.value / 100 - value) <= claim.tolerance / 100


def _matches_sql_claim(
    claim: NumericClaim, clause: str, evidence: list[NumericEvidence], known_columns: set[str]
) -> tuple[bool, bool]:
    columns = _nearest_columns(clause, claim, known_columns)
    currency_match = re.match(r"\s*\**\s*(toman|rial|تومان|ریال)\b", clause[claim.end:])
    currency = {"toman": "toman", "تومان": "toman", "rial": "rial", "ریال": "rial"}.get(currency_match.group(1)) if currency_match else None
    if not columns and set(_METRIC_ALIASES) & _context_terms(clause):
        # The answer names a recognized metric that has no corresponding SQL column.
        return False, False
    statistics = {name for name, pattern in _STAT_WORDS.items() if re.search(pattern, clause)}
    claim_dates = _dates(clause)
    for item in evidence:
        if columns and item.column not in columns:
            continue
        if item.statistic and item.statistic not in statistics:
            continue
        if currency and item.unit and item.unit != currency:
            continue
        if claim_dates and item.dates and not any(_date_matches(date, item.dates) for date in claim_dates):
            continue
        column_parts = set(re.findall(r"\w+", _normalize(item.column).replace("_", " ")))
        if claim.percent and column_parts & {"revenue", "profit", "amount", "sales", "quantity", "count"}:
            if not column_parts & {"ratio", "rate", "pct", "percentage", "percent", "growth", "share", "margin"}:
                continue
        if _matches_number(claim, item.value):
            return True, bool(columns)
    return False, bool(columns)


def verify_grounded_answer(
    draft_answer: str,
    sql_results: list[dict[str, Any]],
    kb_passages: list[dict[str, Any]],
    has_kb_documents: bool = False,
) -> dict[str, Any]:
    warnings: list[str] = []
    successful_queries = [r for r in sql_results if r.get("status") == "success"]
    failed_queries = [r for r in sql_results if r.get("status") == "error"]
    evidence, dates, columns = _extract_sql_evidence(successful_queries)
    passages = [_normalize(p.get("content", "")) for p in kb_passages if p.get("content")]
    kb_numbers = [
        (claim, _context_terms(clause))
        for passage in passages
        for clause in CLAUSE_PATTERN.split(re.sub(r"(?m)^\s*\d+[.)]\s+", "", passage))
        for claim in _parse_numeric_claims(clause)
    ]
    for passage in passages:
        dates.update(_dates(passage))

    if failed_queries and not successful_queries:
        warnings.append("All SQL queries failed; analytical metrics require successful query evidence.")
    if has_kb_documents and not passages:
        warnings.append("Knowledge Base documents exist in this workspace, but none were retrieved. Confirm whether business metric definitions apply.")
    if not any(r.get("rows") for r in successful_queries) and not passages:
        warnings.append("No SQL result rows or retrieved Knowledge Base passages support the answer.")

    # Ignore Markdown list numbering only. Small numbers and years in claims are checked.
    text = re.sub(r"(?m)^\s*(?:[-*]\s+)?(?:\*\*)?\d+[.)](?:\*\*)?\s+", "", _normalize(draft_answer))
    text = _mask_document_citations(text, kb_passages)
    unmatched: list[str] = []
    for clause in CLAUSE_PATTERN.split(text):
        for date in _dates(clause):
            if not _date_matches(date, dates):
                unmatched.append(date)
        for claim in _parse_numeric_claims(clause):
            if _matches_reporting_year(claim, clause, dates):
                continue
            matched, metric_identified = _matches_sql_claim(claim, clause, evidence, columns)
            # An explicit SQL metric must match its own column. KB values may
            # support policy thresholds when the clause makes that context clear.
            policy_context = re.search(r"\b(?:target|threshold|rule|policy|هدف|آستانه|قانون)\b", clause)
            if not matched and (not metric_identified or policy_context):
                terms = _context_terms(clause)
                matched = any(
                    terms & reference_terms and _matches_number(claim, ref.value, ref.percent)
                    for ref, reference_terms in kb_numbers
                )
            if not matched:
                unmatched.append(claim.text)

    if unmatched:
        sample = ", ".join(dict.fromkeys(unmatched[:5]))
        warnings.append(
            f"Some numerical or date claims ({sample}) were not supported by matching SQL results or retrieved passages. "
            "Check the metric, reporting period, unit, or derived calculation."
        )

    return {
        "status": "verified" if not warnings else "needs_review",
        "grounded": not warnings,
        "successful_sql_count": len(successful_queries),
        "kb_passages_used": len(kb_passages),
        "warnings": warnings,
    }
