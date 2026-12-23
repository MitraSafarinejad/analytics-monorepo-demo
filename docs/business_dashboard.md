# Business monitoring dashboard

Glance opens on a Persian business overview by default and supports English LTR through the language selector. The same dashboard components power the overview, sales, finance, customer and product pages. The dashboard calculates metrics locally in SQLite and Python without contacting Gemini. Source management, business documents, authentication and the analytical assistant continue to use their existing paths.

## Design and engineering decisions

OpenPanel informed the compact performance cards, a one-click period comparison, breakdowns and clickable reports. Rill informed the measure/dimension separation, centralized definitions, consistent time context and ranked exploration. Glance uses an original bilingual layout designed for small business managers. [OpenPanel visualizations](https://openpanel.dev/features/data-visualization), [Rill metrics views](https://docs.rilldata.com/developers/build/metrics-view/what-are-metrics-views), [Rill Explore](https://docs.rilldata.com/guide/dashboards/explore).

The existing vanilla JS frontend, local Vazirmatn font and Chart.js library meet the current requirements. The dashboard adds one shared JS controller and a stylesheet. It avoids a frontend framework migration, browser-side business calculations, external chart dependencies and a data warehouse.

## Architecture

```mermaid
flowchart LR
    S[Source synchronization] --> D[(SQLite data and source revisions)]
    D --> R[Semantic resolver]
    C[Workspace dashboard settings] --> R
    K[Confirmed KPI rules] --> R
    R --> J[Validated cardinality and grain]
    J --> M[Deterministic metrics registry and engine]
    M --> A[Authenticated metrics API]
    M --> T[AI assistant metrics tool]
    A --> G[API Gateway]
    G --> UI[Shared bilingual dashboard]
    UI --> P[Lightweight source-status poll]
    P --> G
    UI --> Charts[Chart.js and ranked tables]
```

`semantic_layer.py` resolves columns and relationships within the authenticated workspace. `metrics_engine.py` owns the metrics registry, period handling, aggregation, comparisons and insights. All dashboard templates consume the same response, so selecting a date or breakdown cannot change the formulas. `metrics_routes.py` exposes bounded, authenticated read operations and validated per-workspace configuration. The assistant's `get_business_metrics` tool calls the same engine and returns exact result rows for deterministic grounding and chart generation.

The assistant's dashboard-scope checkbox sends the accepted reporting dates and opaque active filter to the gateway. For explicit single-metric summary or trend questions about that selection, the assistant produces the answer and chart directly from the deterministic engine, without requiring a Gemini call. Other scoped questions use the metrics, series, breakdown and knowledge tools with the same validated context. Uncheck dashboard scope for unrestricted, read-only SQL analysis. Filter values are resolved only within the authorized workspace.

## Semantic model and grain

- Confirmed column roles from the ingestion wizard take precedence. An intentionally unmapped business field remains unmapped. Previously imported tables support a conservative set of exact, well-known column headers. A generic amount alone is insufficient to identify sales. Explicit invoice identifiers, sales amount fields and mapped revenue fields are preferred.
- The dashboard selects one unambiguous transaction dataset, using the confirmed business roles and exact legacy fields. Choose the primary dataset in Settings when several tables describe transactions. This prevents accidentally adding overlapping exports together.
- A distinct invoice identifier defines order count. Unique identifiers indicate invoice-level rows. Repeated identifiers with unconfirmed amount grain disable monetary totals until the user specifies whether each row contains a line amount or a repeated complete invoice amount. Repeated invoice amounts are counted once only when the values and invoice dates are consistent. An invoice-level amount is unavailable in a breakdown that would split the same invoice across multiple product, category, branch or customer groups. Quantities are per recorded line.
- Product and customer relationships use exact key columns and validated reference rows. The engine reads the reference keys, rejects missing or duplicate keys, requires referential coverage and verifies one-to-one or many-to-one cardinality. A failed lookup leaves facts intact and reports the missing relationship. The UI provides explicit selection of reference tables for ambiguous cases. Joins never expand fact rows.
- The explicit rules in the existing `business_kpi_rules.md` are recognized only for matching fields and the documented completed-order definition. The settings form allows other business definitions to be confirmed without interpreting arbitrary prose as executable formulas. A separate net revenue field can also be explicitly designated. The dashboard never sends untrusted source data to a language model.
- Ingestion-normalized Rial columns retain their units. Legacy fields with no unit can be assigned a currency in Settings. Toman source values are normalized to Rial for calculations. The display currency is independent and converts only values tagged Rial. Unknown currencies remain in their recorded units. Profit requires compatible confirmed units or the explicit sample cost formula governing the matching data.

## Metrics registry

| Metric ID | Definition / availability |
|---|---|
| `total_sales` | Sum of all recorded sales amounts, recognizing validated invoice or line grain. Includes all recorded statuses. Disabled if the only confirmed amount is already net. |
| `net_revenue` | A confirmed net amount, separate net revenue field, or approved status-based definition. The sample rule uses completed orders only. It never silently substitutes gross sales. |
| `order_count` | Distinct validated order or invoice IDs. |
| `average_order_value` | Recorded sales divided by distinct orders. A zero denominator is unavailable. |
| `total_cost` | Sum of recorded cost amounts with validated grain, or unit cost times validated quantity. Includes all recorded statuses. |
| `gross_profit` | Net revenue less corresponding cost of goods sold, when the COGS definition, grain and compatible units are established. |
| `gross_margin` | Gross profit divided by positive net revenue, times 100. Changes in margin are percentage points. |
| `net_profit` | Net revenue less all expenses only after the user confirms the complete expense definition. Alternatively subtract validated COGS and a complete explicit additional expense column at invoice-level grain. |
| `unique_customers` | Distinct customer identifiers in eligible purchases when a completed-order definition exists, otherwise recorded customers. A known customer key is preferred to a name when both exist. |
| `new_customers`, `returning_customers` | First observed eligible purchase in the selected window versus an eligible purchase observed before it. Without a confirmed completed-order definition they describe observed recorded activity. Requires valid customer and date history spanning at least 30 days before the period. |
| `products_sold` | Sum of quantity across completed orders when that definition is confirmed, otherwise labeled recorded units. |
| `purchase_frequency` | Distinct eligible purchase orders divided by distinct customers; without a completed-order definition, uses recorded orders. |

The product, category, branch and customer breakdowns reuse these formulas with dimension filters. Revenue rankings initially prefer net revenue when available, otherwise recorded sales, quantity, orders or customers. Users can choose another available ranking measure. The table shows the top 100 and bottom 20 groups for the chosen measure and retains important comparison-only groups with a missing current value, rather than inventing zero. Search can request matching groups from the API beyond the initial subset. A single clickable dimension filter applies consistently across summaries, time series, comparisons, other breakdowns and the assistant's dashboard context.

## Time, comparison and insight policy

API values use Gregorian ISO dates. The UI provides a Persian calendar picker, Persian digits, quick date ranges and custom date inputs. Calendar conversion uses `jdatetime` on the server and the browser's Persian calendar for selection. Today is evaluated using `Asia/Tehran`. The default reporting window ends at the earlier of today and the last observed transaction date, and covers the previous 30 days. A request requires both inclusive endpoints if either is specified. Sources without a valid date column display all records without time filtering. A range is bounded to ten years to keep the result size predictable.

The previous period is offset by the requested range length, so incomplete periods compare the same number of elapsed days. Full Jalali month selections start comparison at the previous Jalali month's first day. If comparable equal-length data or date coverage is unavailable, the comparison is null. Data after today or beyond the last observed date is excluded and the incomplete-period label is shown. Missing observations or an empty range remain null. Net revenue can be zero when existing observed rows are valid but none satisfy the explicit completion rule. Relative change uses `current - previous` divided by a positive previous value. Zero and negative previous values retain absolute change and omit percentages.

The main chart groups by day for ranges up to 45 days, seven-day buckets for ranges up to 180 days, and 30-day buckets for longer ranges. The earlier series is aligned by offsets from the previous period's start. No observations are fabricated for gaps. Charts, KPI cards, tables and breakdowns use exact server values. Chart labels and tooltips reflect the selected display unit.

Insights identify up to two substantial observed KPI changes (at least 10 percent and at least three observed rows in both periods), a product decrease of at least 25 percent when at least three previous distinct orders support it, and source failures or stale schedules. A historical deviation is detected when current sales, net revenue or order count differs by at least 30 percent from the median of three comparable historical windows with sufficient observed rows. The insight engine produces descriptive changes and does not infer a cause. The UI comparison toggle also suppresses period-comparison insights. Scope and historical coverage are displayed with the report.

## API

All Gateway endpoints use `/api/metrics/...`; the corresponding AI service paths omit `/api`. Both layers enforce the authorized `workspace_id`. No report endpoint accepts SQL or expressions supplied by clients.

| HTTP method and path | Response |
|---|---|
| GET `/metrics/dashboard` | Complete report, available metrics, periods, chart points, breakdowns, source state, insight and page configuration |
| GET `/metrics/available` | Metrics, page availability and quality warnings |
| GET `/metrics/summary` | KPI values, comparison period and warnings |
| GET `/metrics/series` | Current and previous aligned time series and period metadata |
| GET `/metrics/breakdowns` | Product, category, branch and customer ranked groups |
| GET `/metrics/status` | Lightweight source states, revisions, latest successful update, attention count and semantic revision |
| GET `/metrics/config` | Workspace settings, available tables and relationships |
| POST `/metrics/config` | Store validated settings for the workspace |

GET analytical operations share `workspace_id` (required in production use), optional paired `start`/`end`, `calendar=gregorian|jalali`, optional `preset=7|30|90|month|all` instead of explicit dates, and optional paired `dimension`/`value`. Rolling presets are evaluated on each refresh against the current data coverage. A breakdown row supplies an opaque 64-character `key` as the filter value. Raw customer names and product identifiers are never sent by the dashboard in the URL. The `label` and `identifier` fields are provided for authorized display and searching. Arbitrary dimensions and cross-workspace source references are rejected.

Example read request:

```http
GET /api/metrics/dashboard?workspace_id=default&start=1403%2F01%2F01&end=1403%2F01%2F31&calendar=jalali
```

The response `metrics` array uses `id`, `label`, `description`, `unit`, `available`, `value`, `previous`, `change`, `change_percent`, and `reason`. Nullable values distinguish unavailable calculations or periods from true zero. Machine units are `rial`, `unspecified`, `count`, `quantity` and `percent`. `series.points` exposes `date`, `end`, `label`, `previous_date`, `previous_label`, `values` and `previous`. Breakdown entries expose `key`, `identifier`, `label`, the same metric IDs in `values` and `previous`, and change information. `period` includes ISO and Jalali endpoints, coverage, `incomplete` and `comparison_available`.

`POST /metrics/config` accepts the following JSON structure. Omit optional IDs or set them to null for automatic resolution.

```json
{
  "dataset_id": null,
  "amount_grain": "auto",
  "net_mode": "auto",
  "net_amount_column": null,
  "completed_status": "completed",
  "cost_mode": "auto",
  "operating_expense_column": null,
  "all_expenses_confirmed": false,
  "legacy_currency": "unspecified",
  "display_currency": "toman",
  "poll_seconds": 30,
  "product_dataset_id": null,
  "customer_dataset_id": null
}
```

`amount_grain` accepts `auto|line|invoice`. `net_mode` accepts `auto|none|already_net|completed|separate`. `cost_mode` accepts `auto|recorded|cogs_total|cogs_unit|all_expenses`. The separate net and expense columns require an explicit primary dataset and validated numeric column. Polling is configurable between 15 and 300 seconds.

## Refresh, reliability and authorization

The browser polls `/metrics/status` without rerunning calculations when source and semantic revisions are unchanged. Successful source commits, source additions, schedule state changes and saved metric configuration trigger a fresh report. Polling pauses while the tab is hidden. Manual refresh and filter requests abort obsolete browser requests and reject outdated workspace or request results. A failed refresh retains the last valid report. Each source indicates manual import, periodic sync, sync in progress, stale schedule, failed synchronization, accepted partial data with a quality alert or disconnection. Manual and periodic data are never represented as a live feed.

The engine reads metadata and validated physical columns from one read-only SQLite snapshot. Identifiers come from the workspace catalog and are quoted. Workspace values use parameter binding. Dimensional filters use the validated token and Python equality, never interpolation into SQL. Existing SQLGlot checks protect the assistant's general SQL tool. Dashboard requests have bounded row scans and a calculation concurrency gate. Source status polling avoids scanning full source tables.

Startup creates `_meta_dashboard_settings` and an index for source synchronization history idempotently. Settings are stored per workspace. Existing ingestion tables and metadata remain compatible. Dashboard calculation and configuration preserve analytical source table schemas and records.

## Screenshots and testing

The screenshots use the repository's existing deterministic demonstration files and were taken from the running frontend and Gateway, backed by an isolated SQLite database. Their values are demonstration data, not production business results.

- [Desktop overview](screenshots/dashboard-desktop.png)
- [Desktop performance breakdown](screenshots/dashboard-desktop-breakdown.png)
- [Mobile overview](screenshots/dashboard-mobile.png)
- [Mobile performance chart](screenshots/dashboard-mobile-chart.png)

Run the unit, integration, and actual browser tests from the repository root as documented in [Data sources](data_sources.md). `tests/e2e/test_onboarding.py` also loads the existing sample datasets and business rules, verifies the default overview, period selection and calendar, comparisons, clickable KPI cards, charts, cross-filters, customer and finance pages, currency settings, workspace isolation and asynchronous refresh. It simulates a failed dashboard request to verify that the last valid report remains visible.

### Verification results (2026-12-23)

| Check | Result |
|---|---|
| AI service full unit and integration suite | 106 passed |
| Gateway suite | 5 passed |
| Browser tests against real local services (Chromium-based Edge) | 2 passed |
| JavaScript syntax checks | All three scripts passed |
| Docker Compose configuration validation | Passed |
| Rendered desktop and mobile dashboard | Inspected, date clipping and mobile range controls corrected |
| Google Sheets and Gemini live calls | Existing mocked integration / scripted agent tests passed. Live external authentication was not used. |
| Target Playwright CI image manifest | Verified for Linux AMD64 |
| Remote GitHub Actions and container runtime | Pending a remote run. The local Docker engine was unavailable. |

All 96 previously passing automated tests remain covered. New tests include independent SQL reconciliation of sample metric values, repeated invoice amounts, invalid lookup cardinality, Persian net revenue, unknown fields, normalized stored currency, zero and negative comparison bases, Jalali calendar ranges, historical deviations, source revision refresh, failed incremental import preserving the last valid result, workspace authorization and the assistant's exact metrics-series chart evidence. The two Python service suites emit the pre-existing Starlette/AnyIO deprecation warning.

The previous GitHub Actions run [51089360835](https://github.com/MitraSafarinejad/analytics-monorepo-demo/actions/runs/51089360835) failed at the browser job's `python -m playwright install --with-deps chromium` step. The public jobs API confirmed that step. Access to the detailed job log returned HTTP 403, so the precise download or OS dependency error could not be established. The workflow now uses the published `mcr.microsoft.com/playwright/python:v1.51.0-noble` image matching the pinned Playwright package and includes browser dependencies and binaries. The image's AMD64 manifest was verified. The Linux container job still needs a remote CI execution. [Playwright Docker guidance](https://playwright.dev/python/docs/docker).

## Limitations and future work

- The MVP selects one primary transaction model per workspace with validated lookup relationships. Combining unrelated fact datasets, historic dimension changes and cross-source expense allocation require explicit modeling before they can be aggregated safely.
- New/returning customer status describes the available transaction history. Incomplete historical exports may omit earlier purchases. The dashboard exposes data coverage and does not infer lifetime customer identity from unavailable history.
- Legacy inputs without confirmed definitions or units may yield unavailable financial metrics. Use source mapping and dashboard definitions to establish the required data. Custom document formulas always require explicit structured configuration before deterministic execution.
- Product/customer rankings limit initial payloads to the top 100 and bottom 20, plus important prior-only groups. Server-side search can locate matching groups outside the initial selection. The engine scans the configured bounded source on full refresh and does not use a persistent cache or warehouse.
- Periodic refresh is not real-time. Source schedule, success, failure and freshness metadata are explicit. The dashboard does not invent an expected refresh interval for manually imported files.
- The existing AI assistant uses live Gemini when configured. The new metric tool is covered with deterministic and mocked-agent tests. Real Gemini, Google Sheets and the remote CI container require their respective runtime credentials or environment.
