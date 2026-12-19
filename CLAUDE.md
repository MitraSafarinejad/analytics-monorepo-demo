# CLAUDE.md — Engineering Guidelines for `analytics-monorepo-demo`

This repository is a shared three-service monorepo (`ai-service/`, `backend/`, `frontend/`) for an AI-powered natural-language data analytics platform (ReAct + SQLGlot + Local FTS5 RAG). Follow these guidelines strictly on every task to preserve service boundaries, security guarantees, and predictable token usage.

---

## 1. Repository Map (Read Before Exploring)

Avoid scanning the entire repository unnecessarily. Use this map to jump directly to relevant files:

```text
analytics-monorepo-demo/
├── ai-service/                        # [WRITABLE — AI Team]
│   ├── app/
│   │   ├── main.py                    # FastAPI routes (/health, /datasets/*, /kb/*, /schema, /chat)
│   │   ├── config.py                  # Env-based settings (GEMINI_API_KEY, GEMINI_MODEL, SQL_ROW_LIMIT)
│   │   ├── database.py                # SQLite schema (_meta_* tables + FTS5 unicode61)
│   │   ├── models.py                  # Shared Pydantic request/response & trace contracts
│   │   ├── storage/local_storage.py   # Workspace-isolated file storage & identifier sanitization
│   │   ├── services/
│   │   │   ├── ingestion_service.py   # CSV/XLSX profiling + PDF/MD/TXT chunking
│   │   │   ├── retrieval_service.py   # Local BM25 (FTS5) + keyword-overlap fallback
│   │   │   └── gemini_service.py      # google-genai wrapper, timing, token usage, synthesis mode
│   │   ├── tools/
│   │   │   ├── knowledge_tool.py      # search_knowledge_base
│   │   │   ├── schema_tool.py         # get_database_schema (profiles, samples, join-key detection)
│   │   │   ├── query_tool.py          # query_database (6-layer SQLGlot gate + mode=ro execution)
│   │   │   ├── chart_tool.py          # create_chart (8 Chart.js v4 types from exact SQL rows)
│   │   │   └── verification_tool.py   # verify_answer (deterministic numeric grounding check)
│   │   └── agent/
│   │       ├── prompts.py             # Workspace-aware ReAct system prompt (EN/FA)
│   │       └── orchestrator.py        # AnalyticsReActAgent loop, self-correction, trace, verification
│   └── tests/
│       ├── test_stage1_ingestion.py   # Ingestion, sanitization, FTS5 indexing tests
│       ├── test_stage2_tools.py       # SQLGlot security, retrieval, charting, verification tests
│       └── test_stage3_agent.py       # Scripted offline ReAct loop & SQL self-correction tests
├── backend/                           # [READ-ONLY — Backend Team] FastAPI API Gateway (:8000)
├── frontend/                          # [READ-ONLY — Frontend Team] Single-page UI (:3000)
└── docs/                              # Architecture, task plan, and demo guides
```

---

## 2. Monorepo Ownership & Cross-Team Handoff (STRICT)

* **`ai-service/` (AI Team — Writable):** All code changes, refactors, and tests must stay strictly inside `ai-service/`.
* **`backend/` (Backend Team — Read-Only):** FastAPI API Gateway (`backend/app/main.py`, `services/ai_client.py`). **DO NOT edit, format, or refactor files here.**
* **`frontend/` (Frontend Team — Read-Only):** SPA UI (`frontend/index.html`, `styles.css`, `app.js`). **DO NOT edit, format, or refactor files here.**

### Cross-Team Handoff Protocol
If a bug fix or feature requires an API contract change in `backend/` or a UI update in `frontend/`:
1. Implement and verify the `ai-service/` changes only (keeping backward compatibility where possible).
2. **Stop before touching `backend/` or `frontend/`.**
3. Output a concise **Handoff Prompt** for the owning team using this structure:
   * **Target Service:** `backend/` or `frontend/`
   * **Reason / Context:** What changed in `ai-service/`
   * **Contract Diff:** Exact endpoint, request/response fields, or status codes affected
   * **Expected Behavior & Edge Cases:** What the owning team should implement and verify

---

## 3. Planning, Scope & Token Discipline

* **Plan First:** Before editing multiple files or modifying agent orchestration/prompts, present a concise staged plan (files to touch, approach, and verification steps) and wait for confirmation.
* **Avoid Over-Engineering:** Prefer simple, deterministic, and maintainable Python solutions. Do not introduce extra abstraction layers, new external dependencies, vector databases, or extra LLM calls unless explicitly requested.
* **Single-Agent Sequential Execution (Default):** Execute tasks step by step in a single context rather than spawning parallel multi-agent sub-tasks by default. Multi-agent fan-out duplicates repo context, spikes token consumption, and increases diff review overhead.
* **Minimal, Scoped Diffs:** Only modify lines directly required for the task. Never reformat unrelated files or touch comments/imports outside your target scope.

---

## 4. Non-Negotiable Architecture & Safety Rules (`ai-service/`)

1. **Defense-in-Depth SQL Security (`app/tools/query_tool.py`):**
   * Never execute raw LLM-generated SQL directly.
   * Preserve all 6 SQLGlot AST validation layers:
     1. Parse with `sqlglot.parse(sql, read="sqlite")` and reject multiple/stacked statements.
     2. Allow only root `exp.Select` or `exp.Union` (CTEs via `WITH` remain `exp.Select`).
     3. Block all DDL/DML/`PRAGMA`/`ATTACH`/`DETACH`/transaction nodes across the full AST walk.
     4. Enforce active-workspace table whitelisting against `_meta_datasets` (block `_meta_*`, `sqlite_master`, and cross-workspace tables).
     5. Enforce `LIMIT <= SQL_ROW_LIMIT` (default `100`) at the AST level.
     6. Execute exclusively over read-only SQLite URI connections (`?mode=ro`).
2. **Zero-Hallucination Charting (`app/tools/chart_tool.py`):**
   * Chart.js v4 configs must bind directly to `state.latest_success_sql["rows"]`. Never trust LLM-retyped numbers for chart datasets.
   * Preserve defensive fallbacks (pie/doughnut >8 slices rolled into `"Other"`; negative values auto-upgraded to `horizontal_bar`).
3. **Deterministic Grounding (`app/tools/verification_tool.py`):**
   * Keep numeric grounding checks deterministic and automatic in `app/agent/orchestrator.py` so unsupported claims are flagged (`Needs Review`) without adding extra LLM calls.
4. **Bounded ReAct Orchestration (`app/agent/orchestrator.py`):**
   * Preserve `max_agent_iterations` (default `6`), SQL self-correction feedback, raw `candidate.content` history preservation for `google-genai`, and the forced plain-text synthesis fallback (`FunctionCallingConfig(mode="NONE")`).
   * Keep `Execution Trace` sanitized—never expose hidden chain-of-thought or internal secrets.
5. **Workspace Isolation & Bilingual Support:**
   * Every file upload, SQLite table lookup, and FTS5 BM25 query must be scoped to `workspace_id`.
   * Preserve English and Persian (`unicode61` FTS5 tokenizer + language-matching system prompt) support.
6. **Secrets Hygiene:**
   * Never hardcode `GEMINI_API_KEY` or credentials. Load all configuration via `app/config.py` and `.env`.

---

## 5. Bug-Fix & Regression Protocol

When fixing a bug in `ai-service/` (especially in `prompts.py`, `orchestrator.py`, `query_tool.py`, or `verification_tool.py`):
1. **Inspect First:** Check the `Execution Trace`, generated SQL, and verification flags to isolate whether the root cause is retrieval, schema/join resolution, SQL generation, charting, or grounding.
2. **Reproduce Offline:** Add or update a focused offline test in `tests/` that reproduces the failure before (or alongside) applying the fix.
3. **Fix with Minimal Blast Radius:** Avoid broad prompt rewrites for narrow deterministic bugs—prefer code-level guardrails over prompt tweaks whenever possible.
4. **Check for Regressions:** Prompt and orchestrator edits frequently break previously working analytical queries. Always run the full offline suite and validate against core live scenarios before merging.

---

## 6. Code Style & Contract Conventions

* Use strict type hints and update Pydantic schemas in `app/models.py` whenever tool or API payloads change.
* Handle malformed uploads, empty query results, and upstream API errors gracefully with explicit, structured error messages—never silently swallow exceptions.
* Keep `token_usage` and `latency_ms` reporting accurate; return `null` for `token_usage` if the provider does not return usage metadata (never fabricate numbers).

---

## 7. Verification & Merge Readiness Checklist

Before considering any task complete:
1. **Run Offline Unit, Security & Agent Tests:**
   ```bash
   pytest ai-service/tests/test_stage1_ingestion.py -v
   pytest ai-service/tests/test_stage2_tools.py -v
   pytest ai-service/tests/test_stage3_agent.py -v
   ```
2. **Audit Diff Scope:** Run `git status` and `git diff --stat` to confirm changes are strictly inside `ai-service/` (and `docs/` if requested).
3. **Live Regression Check (for agent/tool/prompt changes):** Test against the demo datasets (`orders.csv`, `customers.csv`, `products.csv`, `business_kpi_rules.md`) across English and Persian prompts—and run the optional `DeepEval` suite when evaluating prose grounding changes.