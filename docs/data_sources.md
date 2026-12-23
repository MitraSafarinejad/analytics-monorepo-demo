# Data ingestion and synchronization

The data source manager is the normal structured-data entry point in Glance. It supports Persian and English CSV, XLSX and XLS files and read-only Google Sheets connections. The existing analytical tables, schema API, read-only SQL boundary and knowledge document imports remain compatible.

## Architecture

```mermaid
flowchart LR
    UI[Persian source manager and onboarding wizard] --> Gateway[Authenticated FastAPI gateway]
    Gateway --> Routes[AI service source endpoints]
    Routes --> Engine[Sync service]
    Scheduler[SQLite-backed scheduler] --> Engine
    Engine --> Connector[DataConnector.read]
    Connector --> File[CSV / XLSX / XLS]
    Connector --> Sheets[Google Sheets snapshot]
    Connector -. extension .-> Future[REST / Webhooks / Databases / Business apps]
    Engine --> Quality[Mapping and deterministic validation]
    Quality --> SQLite[(SQLite analytical and metadata tables)]
    SQLite --> Analytics[Existing schema / query / chart tools]
    Engine --> Audit[Workspace-scoped original snapshots]
```

`app/services/connectors.py` contains the `DataConnector` and `RemoteConnector` protocols and dispatch registries. A connector returns raw tabular data, sheet choices and the chosen sheet. A remote connector additionally implements `fetch` and a snapshot filename. Authentication and remote retrieval belong to the connector. Validation, mapping, identity, write strategy, audit and history belong to `data_quality.py` and `sync_service.py`. Future connectors can register bounded readers or remote fetchers while reusing the same preview, commit and scheduling operations.

`dlt` was evaluated. Its incremental and merge features are useful for larger connector portfolios, but the current SQLite schema, workspace metadata, explicit row identity confirmation, Persian validation and atomic writes already require product-specific logic. The MVP uses `sqlite3` directly and existing Pandas/OpenPyXL dependencies, plus `xlrd`, `jdatetime` and Google authentication. See the [dlt incremental loading documentation](https://dlthub.com/docs/general-usage/incremental-loading) and [SQLAlchemy destination notes](https://dlthub.com/docs/dlt-ecosystem/destinations/sqlalchemy).

## Ingestion workflow

```mermaid
flowchart TD
    A[Select file or Sheets link] --> B[Bounded read and preview session]
    B --> C[Choose worksheet and inspect rows]
    C --> D[Suggest and confirm column roles]
    D --> E[Choose explicit unique key columns]
    E --> F[Normalize and validate deterministically]
    F --> G{Schema / identity / validation accepted?}
    G -- No --> H[Report row errors and request correction]
    H --> C
    G -- Yes --> I[Choose schedule and write strategy]
    I --> J[Confirm import]
    J --> K[BEGIN IMMEDIATE; check revision and lease]
    K --> L[Compare keys and fingerprints; insert/update/skip]
    L --> M[Write dataset profiles, source metadata and run history]
    M --> N{Committed?}
    N -- Yes --> O[Show counts and update freshness]
    N -- No --> P[Rollback; retain valid data; record failure]
```

The wizard stores a bounded, workspace-scoped preview session in SQLite for 60 minutes by default. Commit revalidates the original snapshot on the server; browser-provided counts and transformed values are never trusted. A committed session returns its existing result if retried. Expired sessions are cleaned up on new previews. Up to 20 active sessions per workspace are allowed.

## Write strategies and identity

- **Incremental** requires explicitly selected key columns. Composite keys are supported. Identical matching rows are skipped, different matching rows are updated, and new keys are inserted. Existing rows absent from a new snapshot are retained. Missing keys and conflicting duplicate keys block the operation; identical duplicate key/row pairs within one input are reported and skipped.
- **Snapshot** requires explicit confirmation of the absence of a reliable key. A changed snapshot requires explicit full replacement or selection of unique keys. Identical rows may be legitimate distinct transactions, so potential duplicates in a keyless snapshot are reported for review and retained when confirmed.
- **Full replacement** is a one-time confirmation for an existing source. All valid existing rows are replaced atomically and the analytical table name is retained. Any rejected input row blocks replacement. Removed row counts are returned. Empty inputs are rejected.
- Exact historical file fingerprints are scoped to the workspace and source; the wizard additionally records a fingerprint of normalized rows to detect reordering and equivalent content. When an identical source is detected, select its existing entry to update it. Legacy clients uploading the same exact file receive the existing `DatasetInfo` response. The legacy API continues automatically profiling new files and keeps date warnings for generic datasets.
- New sources each own their analytical table. `BEGIN IMMEDIATE` serializes writers, while source revisions reject stale previews. Scheduled and manually triggered remote runs claim a ten-minute database lease before network access; successful writes verify the lease token. Interrupted runs are marked failed when a new run takes over. No source rows are automatically deleted.
- A changed column set/order or incompatible type pauses incremental updates. Changing established semantic transformations or adopting a previously unmapped legacy table requires explicit full replacement to prevent mixed currencies or date interpretations.
- Disconnect disables future synchronization and clears the external connection reference. The already imported analytical data and history are retained.

## Persian data quality

- CSV encodings include UTF-8 (including BOM), UTF-16 BOM, Windows-1256 and an explicit Windows-1252 fallback. Comma, semicolon and tab-delimited files are supported. Preview exposes an encoding selector for ambiguous legacy exports.
- Persian/Arabic letters and digits are normalized in identifiers and mapped values. Numeric parsing supports Persian/Arabic decimal and thousands separators. Text identifiers retain leading zeroes. Excel dates are recognized by workbook types; XLS and XLSX support simple zero-padding formats.
- Mapped dates accept Gregorian and Jalali year-first dates, and explicit day/month or month/day order. Ambiguous year-last dates require settings or correction. Dates are stored in Gregorian ISO format and synchronization timestamps display using the Persian calendar.
- Money columns require an explicit currency setting. Rial and Toman values are stored as exact integer rials, using ten rials per toman. Explicit mismatched units, fractional rials and out-of-range values are rejected. Unknown units are stored as numeric values with no conversion. Role and normalized currency metadata are exposed in dataset profiles.
- The validation view reports missing required values, invalid numbers/dates, inconsistent units and duplicate keys. A manual incremental import may explicitly accept valid rows only, with rejected rows reported. Scheduled runs reject invalid input and preserve the last successful data. Error lists are capped at 200 entries with total row counts retained. Original input files/snapshots remain available in server-controlled storage for audit.
- The Persian RTL frontend bundles Vazirmatn v33.003 with its SIL Open Font License in `frontend/vendor`, requiring no external font connection.
- Optional AI suggestions send column names only to the configured Gemini service after the user explicitly requests them. Deterministic mappings take precedence, suggested roles are allowlisted, and user confirmation and server-side validation are required. Imported strings are untrusted evidence in the analytical agent. SQL validation and read-only access remain enforced.

## Google Sheets setup

1. In a Google Cloud project, enable the Sheets API and create a dedicated service account for each business workspace. Do not enable domain-wide delegation.
2. Provision the service credential file on the AI service host using restricted filesystem permissions. Keep credentials outside the repository and all upload directories. In production prefer managed secret storage and short-lived/managed credentials when available.
3. Configure `SHEETS_CREDENTIALS_FILES` in the server environment as a JSON mapping of workspace IDs to credential file paths, e.g. `{"sales":"/run/secrets/sales-sheets.json"}`. On Docker mount each corresponding file read-only via an environment-specific Compose override. A distinct service account identity is enforced per configured workspace.
4. Open the source wizard, choose Google Sheets, and copy the displayed service-account email. In Sheets, share the spreadsheet with that email as **Viewer**. Paste the spreadsheet link into Glance and choose the worksheet.
5. Confirm the column mapping and unique record key. The default proposed frequency is daily; manual, 15-minute, hourly, 6-hour and weekly options are also available. Scheduling is enabled only for an incremental source with a confirmed key.

The connector obtains a token with `spreadsheets.readonly` and calls only the fixed Google Sheets API host. It reads formatted cell values (preserving displayed identifiers and currencies) and never executes formulas locally or writes back. The source read is bounded by the configured size, row, column and cell limits. Transient network and quota errors are retried with bounded exponential backoff. A data sync is a periodic snapshot read followed by incremental database changes; it is not real-time or a Google change feed. See [Google service account sharing](https://developers.google.com/workspace/guides/create-credentials), [Sheets scopes](https://developers.google.com/workspace/sheets/api/scopes) and [quota limits](https://developers.google.com/workspace/sheets/api/limits).

## API contract

Gateway routes have the `/api` prefix. All requests are scoped by the authenticated `workspace_id`; the file upload uses a multipart workspace field, all other source calls use the query parameter.

| Method | AI service path | Payload / effect |
|---|---|---|
| GET | `/sources` | List sources, mappings, schedule and freshness |
| GET | `/sources/sheets/account` | Retrieve workspace service-account email only |
| POST | `/sources/preview/file` | Multipart `file`, optional `sheet`, `encoding`, `source_id` |
| POST | `/sources/preview/sheets` | `link`, optional `sheet`, `source_id` |
| POST | `/sources/suggest` | `session_id`, `options`, `keys`; optional AI suggestion |
| POST | `/sources/validate` | `session_id`, `options`, `keys`; counts and row errors |
| POST | `/sources/commit` | Validation payload plus `name`, `strategy`, `interval_minutes`, `confirm_snapshot`, `confirm_replace`, `allow_rejected` |
| GET | `/sources/{id}/history` | Recent 50 runs with row error details and counts |
| POST | `/sources/{id}/sync` | `{}`; immediate Google Sheets synchronization |
| POST | `/sources/{id}/schedule` | `interval_minutes` (0 means manual) |
| POST | `/sources/{id}/disconnect` | `{}`; stop synchronization, preserve data |

`options` contains `roles` (column identifier to semantic role), `required` (column identifiers), `currency`, `calendar`, and `date_order`. Keys are a list of column identifiers selected by the user. A preview responds with `session_id`, original sample rows, columns, deterministic mapping suggestions, available sheets and row count. Commit responds with `source_id`, `inserted`, `updated`, `skipped`, `rejected`, `removed` and `row_count`.

## Migration and operations

Startup idempotently creates `_meta_data_sources`, `_meta_sync_runs`, `_meta_import_sessions` and `_meta_import_fingerprints`. The versioned migrations `data_sources_v1` and `source_fingerprints_v1` register existing datasets and hash accessible original files within their configured workspace storage. Existing analytical tables are preserved; historic duplicates are not merged or deleted. Back up the database and upload directory before deployment.

`SYNC_POLL_SECONDS` (default 30) controls the in-process scheduler. Due times and leases are persisted in SQLite. Multiple scheduler instances coordinate via the database. `IMPORT_SESSION_MINUTES` controls preview expiration. Process-local concurrency limits are shared with file ingestion. Transient SQLite lock errors receive bounded automatic retries and SQLite also waits briefly for locks. SQLite and the existing gateway's local session store constrain the scale of the MVP. The scheduler runs when the AI service is online and overdue sources are picked up at startup polling.

## Verification

```powershell
cd ai-service
..\.venv\Scripts\python.exe -m pytest -q tests
cd ..\backend
..\.venv\Scripts\python.exe -m pytest -q tests
cd ..
.\.venv\Scripts\python.exe -m pip install -r tests/e2e/requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m pytest -q tests/e2e
node --check frontend/app.js
node --check frontend/sources.js
```

Set `PLAYWRIGHT_BROWSER_EXECUTABLE` to a locally installed Chromium-based browser when needed. Browser tests start isolated AI service and Gateway subprocesses with a temporary database, serve the real static frontend, run Persian onboarding, update an existing source, inspect history and switch workspaces. Google Sheets integration tests use a mocked remote snapshot; real integration requires operator-provided credentials and a shared sheet. Live Gemini mapping suggestions similarly require configured credentials.

### Verification results (2026-12-22)

| Check | Result |
|---|---|
| AI service unit and integration tests | 91 passed (78 pre-existing plus 13 new) |
| Gateway tests | 4 passed (3 pre-existing plus 1 new) |
| Browser onboarding using local Edge Chromium | 1 passed |
| Desktop and mobile browser layout, RTL, workspace switching | Verified in browser test |
| JavaScript syntax checks | Both scripts passed |
| `docker compose config --quiet` | Passed |
| Actual Google Sheets API and Gemini mapping | Mocked tests passed. Live credentials and spreadsheet were not configured for testing. |
| Container build/runtime | Not exercised in this verification run |

The tests cover CSV/XLSX/XLS, Windows-1256, Jalali dates, Persian numeric and money conversion, original leading-zero identifiers, migration, source isolation, duplicate and incremental imports, validation, replacement, rollback, concurrency conflict, scheduled sync and failed sync preservation, and the existing analytics regression suite. The two Python service suites emit the existing Starlette/AnyIO deprecation warning.

### Changed files

| Area | Files |
|---|---|
| AI service routes, settings and schema | `ai-service/app/main.py`, `ai-service/app/source_routes.py`, `ai-service/app/config.py`, `ai-service/app/models.py`, `ai-service/app/database.py`, `ai-service/app/security.py` |
| AI service ingestion and analytics context | `ai-service/app/services/connectors.py`, `ai-service/app/services/data_quality.py`, `ai-service/app/services/sync_service.py`, `ai-service/app/services/ingestion_service.py`, `ai-service/app/storage/local_storage.py`, `ai-service/app/agent/prompts.py` |
| Gateway | `backend/app/main.py`, `backend/app/security.py`, `backend/app/services/ai_client.py` |
| Frontend | `frontend/index.html`, `frontend/styles.css`, `frontend/app.js`, `frontend/sources.js`, `frontend/Dockerfile`, `frontend/vendor/Vazirmatn.woff2`, `frontend/vendor/Vazirmatn-OFL.txt` |
| Tests and CI | `ai-service/tests/test_data_sources.py`, `ai-service/tests/fixtures/persian-sales.xls`, `backend/tests/test_gateway.py`, `tests/e2e/test_onboarding.py`, `tests/e2e/requirements.txt`, `.github/workflows/ai-service-ci.yml` |
| Dependencies and deployment | `ai-service/requirements.txt`, `.env.example`, `docker-compose.yml` |
| Documentation | `ai-service/README.md`, `docs/README.md`, `docs/system_architecture.md`, `docs/data_sources.md` |

## Remaining limitations and dashboard follow-up

- Periodic Google Sheets synchronization scans the complete bounded sheet, so very large source tables need a cursor-capable connector or warehouse architecture. A scheduled read can observe edits made upstream during the read; the local database write remains transactional.
- Audit files are retained on the host. Add an operator-configured retention policy, encrypted-at-rest storage/backups and disk monitoring for production data and audit snapshots. The preview payload is cleared on successful commit; expired previews are removed on subsequent preview creation.
- The MVP preserves uploaded text and formatted values as far as the source permits. Excel formulas without cached values appear as missing cells. Ambiguous encodings/date formats must be corrected through settings. Historic files whose originals were lost cannot be fingerprinted automatically.
- The legacy direct dataset upload endpoint remains compatible with arbitrary tabular uploads and its original inference behavior. Use the wizard for explicit mapping, validation, currency normalization and synchronization.
- Dashboard development should next consume confirmed role and currency metadata, expose source freshness and failed-sync state in KPI views, and use validated joins between source tables before adding voice or real-time features.
