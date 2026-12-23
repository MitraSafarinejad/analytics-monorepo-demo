# Glance — Business Monitoring Dashboard and AI Analyst

An independent, lightweight AI-powered natural-language data analytics platform built as a three-service monorepo. Users can upload their own structured datasets (**CSV / Excel**) and business documents (**PDF / Markdown / TXT**), then ask analytical questions in natural language (English or Persian) to receive grounded answers, validated SQL queries, interactive **Chart.js** visualizations, data tables, and a full **Execution Trace**.

---

## Key Capabilities

- **Dashboard-first monitoring:** Persian RTL and English LTR interfaces share a deterministic semantic layer and Metrics Engine. The language selector is available on sign-in and throughout the app. A Persian locale uses Jalali dates and Persian digits; English uses Gregorian date inputs and English number formatting. Standard KPI values, period comparisons, validated breakdowns and freshness are available without an LLM request.

- **Dynamic User Data Ingestion:** Upload arbitrary CSV/XLSX files into workspace-isolated SQLite tables with automatic column profiling (semantic types, date normalization to `YYYY-MM-DD`, min/max ranges, sample values, and duplicate table protection).
- **Local Knowledge Base (RAG without Vector DB overhead):** Extract and chunk PDF, Markdown, and TXT files locally, indexed with **SQLite FTS5 (`unicode61`)** and ranked with **BM25** (with keyword fallback).
- **True ReAct Agent Loop:** Powered by `google-genai` Function Calling (`gemini-2.5-flash`, configurable). Dynamically selects and chains tools (up to 6 iterations), supports SQL self-correction on execution errors, and records every tool call in an inspectable Execution Trace.
- **Defense-in-Depth SQL Security:** Every LLM-generated query is parsed and validated at the AST level using **SQLGlot** (single `SELECT`/`WITH ... SELECT` only, destructive/DDL/PRAGMA operations blocked, strict active-workspace table whitelist, mandatory `LIMIT 100`, executed over read-only SQLite URI connections `mode=ro`).
- **Hallucination-Free Smart Charting:** Generates Chart.js v4 configs (`line`, `bar`, `horizontal_bar`, `grouped_bar`, `stacked_bar`, `doughnut`, `pie`, `scatter`) directly from executed SQL rows—never from LLM-retyped numbers—with automatic multi-series pivoting and `"Other"` slice rollup.
- **Grounding Verification & Telemetry:** Deterministic verification checks numeric claims against executed SQL outputs and pre-computed aggregates, alongside latency and API token usage reporting.

---

## Monorepo Structure

| Service / Path | Port | Responsibility |
| :--- | :--- | :--- |
| `ai-service/` | `8001` | Core AI engine: ingestion, local storage, SQLite + FTS5 RAG, SQLGlot safety, chart engine, verification, and ReAct orchestrator. |
| `backend/` | `8000` | FastAPI API Gateway: handles frontend requests, multipart upload forwarding, CORS, and upstream error translation (`502`/`504`). Contains zero duplicated AI logic. |
| `frontend/` | `3000` | Single-page HTML/CSS/JS app: dataset & KB uploads, schema inspector, chat UI, Chart.js renderer + PNG export, SQL viewer, and Execution Trace panel. |
| `generate_demo_files.py` | — | Zero-dependency generator for sample 6-month sales CSVs and a KPI rules Markdown document (`sample-data/`). |
| `docs/` | — | Architectural deep dive (`architecture.md`) and live walkthrough (`demo-guide.md`). |

---

## Quickstart (Local Python — No Docker Required)

### 1. Prerequisites & Environment Setup
- Python `3.11+`
- A Google Gemini API key (via Google AI Studio)

Create a `.env` file in the repository root (copied from `.env.example`):

```env
GEMINI_API_KEY=your_actual_gemini_api_key
GEMINI_MODEL=gemini-2.5-flash
DATABASE_PATH=data/app.db
UPLOAD_DIR=data/uploads
MAX_UPLOAD_SIZE_MB=20
SQL_ROW_LIMIT=100
AI_SERVICE_URL=http://127.0.0.1:8001
AUTH_REQUIRED=false
```

Run the following in three terminals from the repository root on Windows:

```powershell
cd ai-service
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
cd frontend
..\.venv\Scripts\python.exe -m http.server 3000 --bind 127.0.0.1
```

Open `http://127.0.0.1:3000`. The local frontend discovers the Gateway on port 8000. Chart.js is bundled locally. To enable authentication, configure credentials before starting the services:

```powershell
.\.venv\Scripts\python.exe backend\setup_auth.py --username analyst --workspace default --workspace test
```

Enter your password when prompted. The helper updates the ignored `.env` with hashed user credentials and random server-held workspace keys. Restart AI Service and Gateway, then sign in with the configured username and password. A local demo without login is available when authentication settings are absent.

## Docker Compose

With Docker Desktop running and `.env` configured:

```bash
docker compose up --build
```

Open `http://127.0.0.1:3000`. Nginx proxies `/api/` to the Gateway; AI Service and Gateway run on the internal Compose network. Set `AUTH_REQUIRED=true`, `SESSION_COOKIE_SECURE=true` and the permitted HTTPS `CORS_ORIGINS` when deploying behind a TLS reverse proxy. Session and rate-limit state are process-local, so use a shared session and rate-limit store before deploying multiple Gateway workers.

## Manual smoke test

1. Sign in if authentication is configured and select the desired workspace.
2. Open the Persian Data Sources page and use the six-step wizard to upload `sample-data/orders.csv`, `customers.csv`, and `products.csv`. Upload `business_kpi_rules.md` from the Knowledge page. Confirm the unique keys, semantic roles and recorded amount units. Use the unspecified currency option for demo amounts without a confirmed Rial or Toman unit.
3. Return to the Overview. Check the KPI cards, date range, previous-period comparison, product breakdown and source status. Confirm data quality warnings and metric availability in the dashboard settings.
4. Open the Finance and Customer pages as available. Select a KPI, change the reporting period, and cross-filter by a product. Check that the values and chart update together.
5. Open the analytical assistant and ask for monthly net revenue. Check the validated metric or SQL evidence, data table, verification and execution trace.
6. Switch workspaces and confirm dashboard values, sources, settings and chat history are scoped correctly.

Run the offline test suites from `ai-service` and `backend` separately using `python -m pytest -q tests`. GitHub Actions also checks the frontend JavaScript. Additional AI Service settings are documented in [ai-service/README.md](../ai-service/README.md).

See [Data ingestion and synchronization](data_sources.md) for the connector architecture, Google Sheets configuration, API contracts, migration, validation rules and browser testing.

See [Business monitoring dashboard](business_dashboard.md) for the semantic model, metric definitions, dashboard API, configuration, Persian time filters, screenshots and verification details.
