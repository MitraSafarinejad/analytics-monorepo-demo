# Implementation Task Plan — Analytics Monorepo Demo

This document tracks the staged implementation, verification status, and remaining production hardening tasks for `analytics-monorepo-demo`.

---

## Stage 1 — Monorepo Foundation, Local Storage & Ingestion
**Status:** Completed & Verified

- [x] Scaffold 3-service monorepo (`ai-service/`, `backend/`, `frontend/`, `docs/`).
- [x] Configure environment management (`config.py`, `.env.example`, `.gitignore`) with zero hardcoded secrets.
- [x] Initialize SQLite schema (`database.py`) with `_meta_workspaces`, `_meta_datasets`, `_meta_kb_documents`, `_meta_kb_chunks`, and `_meta_kb_chunks_fts` (FTS5 `unicode61`).
- [x] Implement workspace-isolated local file storage (`storage/local_storage.py`) with filename and SQL identifier sanitization.
- [x] Implement structured data ingestion (`services/ingestion_service.py`) for CSV/XLSX with size limits, duplicate table protection, ISO date normalization, and semantic column profiling.
- [x] Implement Knowledge Base ingestion for PDF (`pypdf`), Markdown, and TXT with paragraph-aware chunking and FTS5 indexing.
- [x] Define Pydantic data contracts (`models.py`) for datasets, KB documents, chat requests, trace steps, tables, and token usage.
- [x] Add offline unit tests (`tests/test_stage1_ingestion.py`).

---

## Stage 2 — AI Tools, SQLGlot Security & Smart Charting
**Status:** Completed & Verified

- [x] Implement local BM25 retrieval service (`services/retrieval_service.py`) with keyword-overlap fallback.
- [x] Implement `search_knowledge_base` tool (`tools/knowledge_tool.py`).
- [x] Implement `get_database_schema` tool (`tools/schema_tool.py`) with column profiles, sample rows, and automatic join-key detection.
- [x] Implement `query_database` tool (`tools/query_tool.py`) with SQLGlot AST validation, workspace table whitelisting, `LIMIT 100` enforcement, read-only SQLite execution (`mode=ro`), and exact `numeric_summary` calculation.
- [x] Implement `create_chart` tool (`tools/chart_tool.py`) supporting 8 Chart.js v4 types, direct SQL-state data binding, `series_column` pivoting, and pie/doughnut defensive fallbacks.
- [x] Implement `verify_answer` tool (`tools/verification_tool.py`) for deterministic numeric grounding checks.
- [x] Add offline unit & SQL security tests (`tests/test_stage2_tools.py`).

---

## Stage 3 — ReAct Agent Orchestrator (`google-genai`)
**Status:** Completed & Verified

- [x] Implement configurable Gemini client wrapper (`services/gemini_service.py`) with per-call timing logs, token usage extraction, and `FunctionCallingConfig(mode="NONE")` synthesis support.
- [x] Engineer workspace-aware ReAct system prompt (`agent/prompts.py`) supporting parallel Turn-1 discovery, SQL best practices, chart selection matrix, and language matching (English/Persian).
- [x] Implement `AnalyticsReActAgent` (`agent/orchestrator.py`) with real multi-step Function Calling (max 6 iterations), SQL self-correction, sanitized Execution Trace, context-window row capping, forced plain-text synthesis fallback, and automatic deterministic verification.
- [x] Add scripted offline ReAct + self-correction tests (`tests/test_stage3_agent.py`).

---

## Stage 4 — AI Service API & Backend Gateway
**Status:** Completed & Verified

- [x] Expose `ai-service` FastAPI endpoints (`ai-service/app/main.py`): `/health`, `/datasets/upload`, `/datasets`, `/kb/upload`, `/kb/documents`, `/schema`, `/chat`.
- [x] Implement `backend` FastAPI API Gateway (`backend/app/main.py`, `config.py`, `services/ai_client.py`) with CORS, multipart upload forwarding, 240s analytical timeout, and `502`/`504` error handling.

---

## Stage 5 — Frontend SPA & Demo Data
**Status:** Completed & Verified

- [x] Build single-page application (`frontend/index.html`, `styles.css`, `app.js`):
  - [x] Service health & model indicator bar.
  - [x] Dataset upload, listing, and collapsible schema inspector.
  - [x] Knowledge Base document upload and chunk counter.
  - [x] Bilingual chat composer (`dir="auto"`) with quick-prompt chips.
  - [x] Chart.js renderer with PNG download button.
  - [x] Collapsible Query Results table, Generated SQL (with Copy button), Execution Trace, and Grounding/Latency/Token badges.
- [x] Create zero-dependency demo data generator (`generate_demo_files.py`) producing 6-month `orders.csv`, `customers.csv`, `products.csv`, and `business_kpi_rules.md`.
- [x] End-to-end local verification across all 3 services (`:8001`, `:8000`, `:3000`).

---

## Stage 6 — Packaging, Documentation & Post-Demo Enhancements
**Status:** Prepared (Docker untested locally; optional items tracked below)

- [x] Create `Dockerfile` for `ai-service`, `backend`, and `frontend`, plus root `docker-compose.yml`.
- [x] Write `README.md`, `docs/architecture.md`, `docs/demo-guide.md`, and `docs/task-plan.md`.
- [ ] Verify `docker compose up --build` in an environment with Docker Desktop / Docker Engine.
- [ ] Add optional online LLM-as-a-Judge evaluation script (`DeepEval` with Gemini judge) separate from offline `pytest` suite.
- [ ] Optional UI polish: render Markdown tables inside AI prose and refine percentage/abbreviated-number handling in `verification_tool.py`.