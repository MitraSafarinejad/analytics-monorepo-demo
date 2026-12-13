import re
from typing import Any

NUMBER_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)(?![%KkMmBbA-Za-z0-9_])"
)

def _extract_reference_numbers(
    sql_results: list[dict[str, Any]],
    kb_passages: list[dict[str, Any]],
) -> set[float]:
    refs: set[float] = set()

    for res in sql_results:
        if res.get("status") != "success":
            continue
        rows = res.get("rows", [])
        refs.add(float(len(rows)))

        for row in rows:
            for val in row.values():
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    refs.add(round(float(val), 2))
                    refs.add(round(float(val), 0))

        for stats in res.get("numeric_summary", {}).values():
            for stat_val in stats.values():
                if isinstance(stat_val, (int, float)):
                    refs.add(round(float(stat_val), 2))
                    refs.add(round(float(stat_val), 0))

    for passage in kb_passages:
        for match in NUMBER_PATTERN.findall(passage.get("content", "")):
            try:
                num = float(match.replace(",", ""))
                refs.add(round(num, 2))
                refs.add(round(num, 0))
            except ValueError:
                continue

    return refs


def verify_grounded_answer(
    draft_answer: str,
    sql_results: list[dict[str, Any]],
    kb_passages: list[dict[str, Any]],
    has_kb_documents: bool = False,
) -> dict[str, Any]:
    warnings: list[str] = []
    successful_queries = [r for r in sql_results if r.get("status") == "success"]
    failed_queries = [r for r in sql_results if r.get("status") == "error"]

    if failed_queries and not successful_queries:
        warnings.append(
            "All SQL queries failed; the final answer must explicitly explain the failure and not report fabricated metrics."
        )

    if has_kb_documents and not kb_passages:
        warnings.append(
            "Knowledge Base documents exist in this workspace, but none were retrieved. Confirm whether business metric definitions apply."
        )

    # Extract notable numeric claims (ignoring tiny ordinals/years like 1..12 or 2020..2030)
    claimed_numbers: list[float] = []
    for raw in NUMBER_PATTERN.findall(draft_answer):
        try:
            val = float(raw.replace(",", ""))
            if abs(val) > 12 and not (1990 <= val <= 2035 and val.is_integer()):
                claimed_numbers.append(val)
        except ValueError:
            continue

    ref_numbers = _extract_reference_numbers(successful_queries, kb_passages)
    unmatched: list[float] = []

    if claimed_numbers and successful_queries:
        for num in claimed_numbers:
            matched = any(
                abs(num - ref) <= max(0.5, abs(ref) * 0.015)
                for ref in ref_numbers
            )
            if not matched:
                unmatched.append(num)

    if unmatched:
        # Note: percentage changes or derived ratios can legitimately differ from raw cells,
        # so flag them clearly as a warning for the agent to double-check.
        sample_unmatched = sorted(set(unmatched))[:5]
        warnings.append(
            f"Some numbers in the draft ({sample_unmatched}) were not directly found in raw SQL results or aggregates. "
            "Verify they are accurate derived ratios/percentages or correct them before answering."
        )

    return {
        "status": "verified" if not warnings else "needs_review",
        "grounded": len(warnings) == 0,
        "successful_sql_count": len(successful_queries),
        "kb_passages_used": len(kb_passages),
        "warnings": warnings,
    }