import math
from typing import Any

PALETTE = [
    {"bg": "rgba(37, 99, 235, 0.78)", "border": "rgba(37, 99, 235, 1)"},    # Blue
    {"bg": "rgba(16, 185, 129, 0.78)", "border": "rgba(16, 185, 129, 1)"},  # Emerald
    {"bg": "rgba(245, 158, 11, 0.78)", "border": "rgba(245, 158, 11, 1)"},  # Amber
    {"bg": "rgba(239, 68, 68, 0.78)", "border": "rgba(239, 68, 68, 1)"},    # Red
    {"bg": "rgba(139, 92, 246, 0.78)", "border": "rgba(139, 92, 246, 1)"},  # Violet
    {"bg": "rgba(6, 182, 212, 0.78)", "border": "rgba(6, 182, 212, 1)"},    # Cyan
    {"bg": "rgba(236, 72, 153, 0.78)", "border": "rgba(236, 72, 153, 1)"},  # Pink
    {"bg": "rgba(100, 116, 139, 0.78)", "border": "rgba(100, 116, 139, 1)"},# Slate
]

SUPPORTED_CHART_TYPES = {
    "line",
    "bar",
    "horizontal_bar",
    "grouped_bar",
    "stacked_bar",
    "doughnut",
    "pie",
    "scatter",
}


def _to_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _pretty_label(col_name: str) -> str:
    return col_name.replace("_", " ").strip().title()


def build_chart_config(
    rows: list[dict[str, Any]],
    chart_type: str,
    title: str,
    x_column: str,
    y_columns: list[str],
    series_column: str | None = None,
    x_axis_label: str | None = None,
    y_axis_label: str | None = None,
) -> dict[str, Any]:
    if not rows:
        return {
            "status": "error",
            "error": "Cannot create a chart because the query returned no rows.",
        }

    available_cols = list(rows[0].keys())
    chart_type = chart_type.strip().lower()
    if chart_type not in SUPPORTED_CHART_TYPES:
        return {
            "status": "error",
            "error": f"Unsupported chart_type '{chart_type}'. Choose from: {sorted(SUPPORTED_CHART_TYPES)}.",
        }

    if x_column not in available_cols:
        return {
            "status": "error",
            "error": f"x_column '{x_column}' not found. Available columns: {available_cols}.",
        }

    if not y_columns:
        return {"status": "error", "error": "At least one y_column must be specified."}
    if chart_type in {"pie", "doughnut", "scatter"} and (len(y_columns) != 1 or series_column):
        return {"status": "error", "error": "Pie, doughnut and scatter require a single y_column and no series_column."}

    missing_y = [c for c in y_columns if c not in available_cols]
    if missing_y:
        return {
            "status": "error",
            "error": f"y_column(s) {missing_y} not found. Available columns: {available_cols}.",
        }

    if series_column and series_column not in available_cols:
        return {
            "status": "error",
            "error": f"series_column '{series_column}' not found. Available columns: {available_cols}.",
        }
    numeric_columns = y_columns + ([x_column] if chart_type == "scatter" else [])
    if any(isinstance(row.get(col), int) and abs(row[col]) > 2**53 - 1 for row in rows for col in numeric_columns):
        return {"status": "error", "error": "Chart values exceed JavaScript's exact integer range; scale explicitly in SQL."}

    x_title = x_axis_label or _pretty_label(x_column)
    y_title = y_axis_label or _pretty_label(y_columns[0])

    # 1. Scatter plot (numeric x vs numeric y)
    if chart_type == "scatter":
        y_col = y_columns[0]
        points = []
        for r in rows:
            xv = _to_number(r.get(x_column))
            yv = _to_number(r.get(y_col))
            if xv is not None and yv is not None:
                points.append({"x": xv, "y": yv})
        if not points:
            return {"status": "error", "error": "Scatter chart requires numeric x and y columns."}

        config = {
            "type": "scatter",
            "data": {
                "datasets": [
                    {
                        "label": f"{_pretty_label(y_col)} vs {_pretty_label(x_column)}",
                        "data": points,
                        "backgroundColor": PALETTE[0]["bg"],
                        "borderColor": PALETTE[0]["border"],
                        "pointRadius": 5,
                    }
                ]
            },
            "options": {
                "responsive": True,
                "maintainAspectRatio": False,
                "plugins": {
                    "title": {"display": True, "text": title, "font": {"size": 15}},
                    "legend": {"display": True, "position": "top"},
                },
                "scales": {
                    "x": {"title": {"display": True, "text": x_title}},
                    "y": {"title": {"display": True, "text": y_title}},
                },
            },
        }
        return {"status": "success", "chart_type": "scatter", "series_count": 1, "point_count": len(points), "chart_config": config}

    # 2. Pie / Doughnut (part-to-whole with automatic "Other" grouping if > 8 slices)
    if chart_type in {"pie", "doughnut"}:
        y_col = y_columns[0]
        pairs: list[tuple[str, float]] = []
        for r in rows:
            val = _to_number(r.get(y_col))
            if val is not None:
                pairs.append((str(r.get(x_column, "Unknown")), val))

        if not pairs or not any(v != 0 for _, v in pairs):
            return {"status": "error", "error": "Pie charts require non-zero numeric values."}
        if any(v < 0 for _, v in pairs):
            # Negative values do not work on pie charts -> auto-upgrade to horizontal bar
            chart_type = "horizontal_bar"
        else:
            pairs.sort(key=lambda item: item[1], reverse=True)
            if len(pairs) > 8:
                top_items = pairs[:7]
                other_sum = math.fsum(v for _, v in pairs[7:])
                other_label = "Other (remaining)" if any(label == "Other" for label, _ in top_items) else "Other"
                pairs = top_items + [(other_label, other_sum)]

            labels = [p[0] for p in pairs]
            values = [p[1] for p in pairs]
            bg_colors = [PALETTE[i % len(PALETTE)]["bg"] for i in range(len(labels))]
            border_colors = [PALETTE[i % len(PALETTE)]["border"] for i in range(len(labels))]

            config = {
                "type": chart_type,
                "data": {
                    "labels": labels,
                    "datasets": [
                        {
                            "label": _pretty_label(y_col),
                            "data": values,
                            "backgroundColor": bg_colors,
                            "borderColor": border_colors,
                            "borderWidth": 1.5,
                        }
                    ],
                },
                "options": {
                    "responsive": True,
                    "maintainAspectRatio": False,
                    "plugins": {
                        "title": {"display": True, "text": title, "font": {"size": 15}},
                        "legend": {"display": True, "position": "right"},
                    },
                },
            }
            return {"status": "success", "chart_type": chart_type, "series_count": 1, "point_count": len(labels), "chart_config": config}

    # 3. Line, Bar, Horizontal Bar, Grouped Bar, Stacked Bar
    chartjs_type = "line" if chart_type == "line" else "bar"
    is_horizontal = chart_type == "horizontal_bar"
    is_stacked = chart_type == "stacked_bar"

    datasets: list[dict[str, Any]] = []
    labels: list[str] = []

    if series_column:
        if len(y_columns) != 1:
            return {"status": "error", "error": "A pivoted chart requires exactly one numeric y_column."}
        # Pivot long-format rows (x_column, series_column, y_columns[0]) into multi-series datasets
        y_col = y_columns[0]
        seen_x: list[str] = []
        seen_series: list[str] = []
        lookup: dict[tuple[str, str], float | None] = {}

        for r in rows:
            xv = str(r.get(x_column, ""))
            sv = str(r.get(series_column, "Other"))
            yv = _to_number(r.get(y_col))
            if xv not in seen_x:
                seen_x.append(xv)
            if sv not in seen_series:
                seen_series.append(sv)
            if (xv, sv) in lookup:
                return {"status": "error", "error": "Duplicate x/series values; aggregate explicitly in SQL before charting."}
            lookup[(xv, sv)] = yv

        labels = seen_x
        if len(seen_series) > 8:
            return {"status": "error", "error": "Chart has more than eight series; filter or group categories in SQL."}
        for idx, series_name in enumerate(seen_series):
            color = PALETTE[idx % len(PALETTE)]
            ds_obj: dict[str, Any] = {
                "label": series_name,
                "data": [lookup.get((xv, series_name)) for xv in labels],
                "backgroundColor": color["bg"],
                "borderColor": color["border"],
                "borderWidth": 2,
            }
            if chartjs_type == "line":
                ds_obj["fill"] = False
                ds_obj["tension"] = 0.25
                ds_obj["pointRadius"] = 3.5
            else:
                ds_obj["borderRadius"] = 4
            datasets.append(ds_obj)
    else:
        labels = [str(r.get(x_column, "")) for r in rows]
        for idx, y_col in enumerate(y_columns):
            color = PALETTE[idx % len(PALETTE)]
            values = [_to_number(r.get(y_col)) for r in rows]
            ds_obj = {
                "label": _pretty_label(y_col),
                "data": values,
                "backgroundColor": color["bg"],
                "borderColor": color["border"],
                "borderWidth": 2,
            }
            if chartjs_type == "line":
                ds_obj["fill"] = len(y_columns) == 1
                ds_obj["backgroundColor"] = (
                    "rgba(37, 99, 235, 0.14)" if len(y_columns) == 1 else color["bg"]
                )
                ds_obj["tension"] = 0.28
                ds_obj["pointRadius"] = 4
            else:
                ds_obj["borderRadius"] = 5
            datasets.append(ds_obj)

    if not any(v is not None for dataset in datasets for v in dataset["data"]):
        return {"status": "error", "error": "Chart requires at least one numeric value."}

    scales: dict[str, Any] = {
        "x": {
            "stacked": is_stacked,
            "title": {"display": True, "text": y_title if is_horizontal else x_title},
            "beginAtZero": is_horizontal,
        },
        "y": {
            "stacked": is_stacked,
            "title": {"display": True, "text": x_title if is_horizontal else y_title},
            "beginAtZero": not is_horizontal,
        },
    }

    config = {
        "type": chartjs_type,
        "data": {
            "labels": labels,
            "datasets": datasets,
        },
        "options": {
            "indexAxis": "y" if is_horizontal else "x",
            "responsive": True,
            "maintainAspectRatio": False,
            "interaction": {"mode": "index", "intersect": False},
            "plugins": {
                "title": {"display": True, "text": title, "font": {"size": 15}},
                "legend": {"display": len(datasets) > 1, "position": "top"},
            },
            "scales": scales,
        },
    }

    return {
        "status": "success",
        "chart_type": chart_type,
        "series_count": len(datasets),
        "point_count": len(labels),
        "chart_config": config,
    }
