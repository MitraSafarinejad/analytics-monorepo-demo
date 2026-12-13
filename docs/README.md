# Analytics Monorepo Demo — AI Data Analyst (ReAct + SQLGlot + Local RAG)

An independent, lightweight AI-powered natural-language data analytics platform built as a three-service monorepo. Users can upload their own structured datasets (**CSV / Excel**) and business documents (**PDF / Markdown / TXT**), then ask analytical questions in natural language (English or Persian) to receive grounded answers, validated SQL queries, interactive **Chart.js** visualizations, data tables, and a full **Execution Trace**.

---

## Key Capabilities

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
AI_SERVICE_URL=[http://127.0.0.1:8001](http://127.0.0.1:8001)