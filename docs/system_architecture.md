# System Architecture — Analytics Monorepo Demo

## 1. Overview & Design Philosophy

**Analytics Monorepo Demo** is a lightweight, production-minded AI analytics platform built as a three-service monorepo. Users upload their own structured datasets (**CSV / Excel**) and business documents (**PDF / Markdown / TXT**), then ask natural-language analytical questions (English or Persian) to receive grounded answers, validated SQL, interactive **Chart.js** visualizations, data tables, and a transparent **Execution Trace**.

Core engineering principles:
- **Clear Service Boundaries:** Frontend handles UI/visualization, Backend acts strictly as an API Gateway, and AI Service owns all data ingestion, local persistence, retrieval, SQL safety, charting, and agent orchestration.
- **Workspace Isolation by Design:** Although the MVP runs on a single active workspace (`default`), every file path, metadata record, FTS5 index entry, and SQLGlot table whitelist is scoped to `workspace_id` for clean multi-tenant expansion.
- **Deterministic Guardrails Around Probabilistic LLMs:** The LLM decides *which* tools to invoke and *what* SQL/chart to request, while deterministic Python code enforces SQL security (SQLGlot AST), executes read-only queries, builds charts directly from SQL rows, and verifies numeric grounding.

---

## 2. Monorepo Service Topology

| Service | Port | Stack | Responsibility |
| :--- | :--- | :--- | :--- |
| **`frontend/`** | `3000` | HTML, CSS, Vanilla JS, Chart.js v4 | Dataset & Knowledge Base uploads, schema inspection, bilingual chat UI (`dir="auto"`), interactive charts + PNG export, SQL viewer, and Execution Trace panel. |
| **`backend/`** | `8000` | FastAPI, `httpx`, Pydantic | Application API Gateway: CORS, multipart upload forwarding, upstream error handling (`502`/`504`), and request routing with 240s timeout for multi-step agent loops. Zero duplicated AI logic. |
| **`ai-service/`** | `8001` | Python 3.11, FastAPI, SQLite, `google-genai`, SQLGlot, `pandas`, `pypdf` | Data ingestion & profiling, local storage, FTS5 BM25 RAG, SQLGlot security gate, smart chart engine, grounding verification, and ReAct orchestration. |

---

## 3. End-to-End Data & Request Flows

### Business monitoring dashboard

The default Persian dashboard reads the existing validated analytical tables and source revision metadata through the lightweight semantic layer and deterministic Metrics Engine. The read-only dashboard API shares a centralized registry with the AI assistant's metrics tool. For the architecture diagram, definitions, authorization boundary and UI polling workflow, see [Business monitoring dashboard](business_dashboard.md).

### 3.1 Structured Data Ingestion (`POST /api/datasets/upload`)
The legacy upload endpoint remains compatible. New sources use the six-step source wizard, `DataConnector` interface, validation and transactional synchronization engine described in [Data ingestion and synchronization](data_sources.md). Exact repeated legacy uploads now return their existing dataset.
1. `frontend` sends a multipart file (`CSV`, `XLSX`, `XLS`) to `backend`, which forwards it to `ai-service`.
2. `ingestion_service.py` validates file extension and size (`MAX_UPLOAD_SIZE_MB=20`), decodes the file into a `pandas.DataFrame`, and rejects empty/corrupted files gracefully.
3. Identifiers (table and column names) are sanitized; duplicate table names are auto-suffixed (`sales` -> `sales_2`) so existing datasets are never overwritten.
4. Date-like columns are normalized to ISO `YYYY-MM-DD` for reliable SQLite date functions (`strftime`).
5. A column profile (`sqlite_type`, `semantic_type`, `null_count`, `distinct_count`, `min`/`max`, `sample_values`) is computed and stored in `_meta_datasets`.
6. The original uploaded file is preserved under `ai-service/data/uploads/{workspace_id}/datasets/`, and the normalized table is imported into SQLite.

### 3.2 Knowledge Base Ingestion (`POST /api/kb/upload`)
1. Supports `.pdf` (`pypdf` with page markers), `.md`, and `.txt`.
2. Text is split into paragraph-aware overlapping chunks (~750 chars, 120-char overlap).
3. The raw file is preserved under `ai-service/data/uploads/{workspace_id}/knowledge_base/`.
4. Metadata and chunks are stored in `_meta_kb_documents` and `_meta_kb_chunks`, and indexed into the `_meta_kb_chunks_fts` virtual table (**SQLite FTS5** with `unicode61` tokenizer).

### 3.3 Analytical Query Execution (`POST /api/chat`)
1. `backend` forwards `{ question, workspace_id }` to `ai-service/chat`.
2. `AnalyticsReActAgent` builds workspace-aware system instructions listing available tables and KB documents, then runs a real **Gemini Function Calling** ReAct loop (up to `max_agent_iterations=6`).
3. Every tool call is timed and recorded as a sanitized `TraceStep` (no hidden chain-of-thought exposed).
4. The final `ChatResponse` returns `answer`, `sql`, `table`, `chart`, `trace`, `token_usage` (or `null` when unavailable), `latency_ms`, and `verification`.

---

## 4. Local Storage & SQLite Schema

All internal metadata tables use the `_meta_` prefix so the SQL security layer can strictly separate system tables from user-uploaded analytical tables:

```text
ai-service/data/
├── app.db
└── uploads/
    └── default/
        ├── datasets/
        └── knowledge_base/
```

| Table | Type | Purpose |
| :--- | :--- | :--- |
| `_meta_workspaces` | Relational | Workspace registry (`id`, `name`, `created_at`). |
| `_meta_datasets` | Relational | Uploaded dataset metadata, sanitized `table_name`, `stored_path`, `row_count`, and JSON column profiles. |
| `_meta_kb_documents` | Relational | Uploaded KB document metadata (`filename`, `file_type`, `chunk_count`, `char_count`). |
| `_meta_kb_chunks` | Relational | Chunked document passages linked to `document_id` and `workspace_id`. |
| `_meta_kb_chunks_fts` | Virtual (`FTS5`) | Full-text BM25 search index (`unicode61` tokenizer for English & Persian). |
| `<user_table>` | Relational | Dynamically created analytical tables imported from user uploads. |

---

## 5. ReAct Agent Architecture (`ai-service/app/agent/`)

The agent uses a dynamic **Reason -> Act -> Observe** loop via `google-genai` (configurable via `GEMINI_MODEL`, default `gemini-2.5-flash`):

| Tool | File | Responsibility |
| :--- | :--- | :--- |
| `search_knowledge_base` | `tools/knowledge_tool.py` | BM25 search over `_meta_kb_chunks_fts` scoped to `workspace_id`, with keyword-overlap fallback. |
| `get_database_schema` | `tools/schema_tool.py` | Returns rich column profiles, `min`/`max`, sample values, 3 sample rows, and auto-detected join keys across tables. |
| `query_database` | `tools/query_tool.py` | Validates SQL via SQLGlot, executes on a read-only SQLite connection, and computes exact `numeric_summary` (`sum`, `avg`, `min`, `max`). |
| `create_chart` | `tools/chart_tool.py` | Builds Chart.js v4 configs directly from `state.latest_success_sql["rows"]` (zero LLM-retyped numbers). |
| `verify_answer` | `tools/verification_tool.py` | Deterministic grounding check comparing notable numbers in the answer against executed SQL results, aggregates, and KB passages. |

### Orchestration Safeguards
- **Parallel Discovery:** System prompt instructs the agent to call `search_knowledge_base` and `get_database_schema` together in Turn 1 when both exist, cutting round-trip latency.
- **SQL Self-Correction:** If `query_database` returns a validation or SQLite execution error, the error is fed back as an observation so the agent diagnoses and retries—visible in the Execution Trace.
- **Exact Model Content Preservation:** Raw `candidate.content` objects are appended to conversation history to preserve multi-turn function calling and Gemini 2.5+ internal signatures.
- **Iteration Cap & Forced Synthesis:** If `max_agent_iterations` is reached while still requesting tools, a final pass with `FunctionCallingConfig(mode="NONE")` guarantees a plain-text grounded answer.
- **Automatic Grounding Check:** If the agent skips manual `verify_answer`, the orchestrator runs deterministic verification automatically with zero extra LLM calls.

---

## 6. SQL Security Boundary (`ai-service/app/tools/query_tool.py`)

Every LLM-generated SQL query passes through a six-layer defense-in-depth gate:
1. **AST Parsing:** Parsed with `sqlglot.parse(sql, read="sqlite")`; rejects syntax errors and multiple/stacked statements (`len(expressions) != 1`).
2. **Root Statement Check:** Permits only `exp.Select` or `exp.Union` (CTEs via `WITH` remain `exp.Select`).
3. **Full AST Walk:** Blocks any nested `Insert`, `Update`, `Delete`, `Drop`, `Alter`, `Create`, `Command`, `Pragma`, `Attach`, `Detach`, `Transaction`, `Merge`, or `TruncateTable` node.
4. **Workspace Table Whitelist:** Extracts all physical `exp.Table` nodes (excluding `exp.CTE` aliases) and verifies each exists in `_meta_datasets` for the active `workspace_id`. Blocks `_meta_*`, `sqlite_master`, and cross-workspace tables.
5. **AST Row Limit Cap:** Enforces `LIMIT <= SQL_ROW_LIMIT` (default `100`).
6. **Read-Only Execution:** Runs against SQLite URI mode `?mode=ro`.

---

## 7. Smart Visualization Engine (`ai-service/app/tools/chart_tool.py`)

- **Supported Types:** `line`, `bar`, `horizontal_bar`, `grouped_bar`, `stacked_bar`, `doughnut`, `pie`, `scatter`.
- **Automatic Multi-Series Pivoting:** When `series_column` is provided (e.g., `region`), long-format SQL rows `(month, region, revenue)` are deterministically pivoted into aligned multi-series Chart.js datasets.
- **Defensive Fallbacks:** Pie/doughnut charts with >8 slices roll the tail into `"Other"`; negative values in pie/doughnut requests auto-upgrade to `horizontal_bar`.

---

## 8. Intentional MVP Trade-offs & Production Roadmap

| Area | Current MVP Choice | Production Evolution |
| :--- | :--- | :--- |
| **Database** | Local SQLite (`WAL` + `mode=ro`) | PostgreSQL / DuckDB with per-tenant schemas and DB-level read-only roles. |
| **RAG** | Local SQLite FTS5 (`BM25`) | Hybrid search (BM25 + dense embeddings via `pgvector`) with cross-encoder reranking. |
| **Auth & Tenancy** | Single `default` workspace (schema-isolated) | OAuth/JWT authentication mapping users to isolated workspace IDs. |
| **UX Latency** | Single JSON response | Server-Sent Events (SSE) streaming live ReAct steps to the UI. |
| **Evaluation** | Offline `pytest` unit & scripted ReAct tests | Automated CI/CD DeepEval suite (Gemini judge) over golden analytical Q&A datasets. |
