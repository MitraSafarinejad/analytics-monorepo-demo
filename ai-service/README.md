# AI service configuration and operational checks

Run the service and its offline tests from `ai-service` using the existing Python virtual environment.

```bash
python -m pip install -r requirements.txt
python -m pytest -q tests
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

The GitHub Actions workflow runs the offline suite on pushes and pull requests affecting this service. It does not require a Gemini key.

## Settings

The existing `.env` in the repository root or `ai-service` can contain these settings. Environment variables also work.

| Setting | Default | Purpose |
| --- | --- | --- |
| `MAX_UPLOAD_SIZE_MB` | `20` | Maximum uploaded file size |
| `MAX_DATASET_ROWS` | `250000` | Maximum imported data rows |
| `MAX_DATASET_COLUMNS` | `500` | Maximum imported columns |
| `MAX_DATASET_CELLS` | `2000000` | Maximum imported cell count |
| `MAX_DOCUMENT_CHARS` | `2000000` | Maximum extracted document text |
| `SQL_ROW_LIMIT` | `100` | Maximum returned query rows |
| `SQL_QUERY_TIMEOUT_SECONDS` | `5` | SQLite query deadline |
| `SQL_MAX_VALUE_BYTES` | `1000000` | Maximum SQLite value or row size |
| `MAX_AGENT_ITERATIONS` | `6` | Maximum model tool turns before synthesis |
| `MAX_AGENT_TOOL_CALLS` | `12` | Maximum executed tool calls per question |
| `AGENT_TIMEOUT_SECONDS` | `90` | Agent time budget |
| `GEMINI_REQUEST_TIMEOUT_SECONDS` | `30` | Maximum Gemini request timeout |
| `GEMINI_MAX_OUTPUT_TOKENS` | `8192` | Maximum generated tokens per model call |
| `MAX_TOOL_CONTEXT_CHARS` | `50000` | Maximum serialized tool context per call |
| `REQUESTS_PER_MINUTE` | `60` | Process-local request limit per connecting IP |
| `MAX_CONCURRENT_CHATS` | `4` | Concurrent chat requests per process |
| `MAX_CONCURRENT_INGESTIONS` | `2` | Concurrent file conversions per process |
| `CORS_ORIGINS` | Local frontend origins | Comma-separated permitted browser origins |
| `AUTH_REQUIRED` | `false` | Require workspace bearer credentials |
| `WORKSPACE_API_KEYS` | `{}` | JSON object mapping canonical workspace IDs to credentials |

## Workspace access

For external deployments, configure `AUTH_REQUIRED=true` and `WORKSPACE_API_KEYS` with randomly generated, secret per-workspace credentials. Keep them in the server environment. Supplying a nonempty key map also enables authentication. A missing key map with authentication required prevents startup.

All workspace endpoints accept `Authorization: Bearer <workspace credential>`. A missing or invalid credential returns `401`, and a valid credential for a different workspace returns `403`. `/health` remains public for liveness checks. The Gateway supplies these credentials after authenticating the user and checking workspace membership. The default local configuration also supports a single-workspace demo without sign-in.

## Compatibility and data quality

- CSV, XLSX and legacy XLS imports preserve identifier strings, original column names and zero-padded Excel identifiers when a simple zero display format is used. The source-management wizard adds explicit semantic mappings, Persian normalization, validation, incremental synchronization, and a read-only Google Sheets connector. Legacy generic uploads preserve ambiguous or invalid date strings with warnings.
- Existing tables remain available. Reimport from the source file to recover information lost by older ingestion versions. Initialization automatically rebuilds the FTS index using normalized Persian/Arabic search text while retaining original document passages.
- When SQL includes a limit or offset or reaches the configured row cap, the tool reports `result_limited=true` and omits returned-row statistics. Request population-level metrics using explicit SQL aggregates.
- Grounding checks numeric claims and dates against available evidence. `needs_review` can flag a valid derived calculation that was not returned by a query. Chart pivots require unique x/series pairs and at most eight series, with missing values represented as null.

## Gateway and frontend integration

The Gateway authenticates configured users, checks workspace membership, and attaches the corresponding server-held bearer credential to calls to `/datasets`, `/datasets/upload`, `/kb/documents`, `/kb/upload`, `/schema` and `/chat`. It forwards `401`, `403`, `413` and `429` responses, rejects explicitly empty workspace IDs, streams bounded uploads, and reuses its HTTP client. The browser uses an HttpOnly session cookie rather than service credentials. Sign-in setup and launch commands are documented in [docs/README.md](../docs/README.md).

The frontend handles workspace switching, file limits, column `original_name` and `warnings`, verification warnings and API failures. In Docker it uses the same-origin Nginx proxy; a local static server can discover the Gateway on port 8000. Chart.js is bundled locally.

Docker Compose keeps AI Service and Gateway internal and publishes only the frontend on loopback. Use TLS at the public entry point, configure allowed origins and manage credentials securely when deploying externally. Session state and rate limits are process-local; multiple workers need a shared session and rate-limit store.

See [Data ingestion and synchronization](../docs/data_sources.md) for configuration, API contracts, migrations, schedules, and testing.

The deterministic Metrics Engine and Semantic Layer expose `/metrics/dashboard`, `/metrics/summary`, `/metrics/series`, `/metrics/breakdowns`, `/metrics/status`, `/metrics/available`, and workspace-scoped GET/POST `/metrics/config`. See [Business monitoring dashboard](../docs/business_dashboard.md) for metric definitions, validated relationships, configuration, period handling and API examples. The assistant's `get_business_metrics` tool reuses the same engine.
