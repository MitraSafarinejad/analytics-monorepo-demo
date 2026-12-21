const configuredBase = document.querySelector('meta[name="analytics-api-base"]')?.content.trim();
let API_BASE = (configuredBase || "/api").replace(/\/$/, "");
let workspaceId = null;
let sessionState = null;
let workspaceGeneration = 0;
let chatBusy = false;
let uploadBusy = false;
const chartInstances = new Map();

let chartCounter = 0;

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function renderSimpleMarkdown(text) {
  const safe = escapeHtml(text || "");
  const lines = safe.split(/\r?\n/);
  let html = "";
  let inList = false;
  let tableRows = [];

  const formatInline = (str) =>
    str
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");

  const flushList = () => {
    if (inList) {
      html += "</ul>";
      inList = false;
    }
  };

  const flushTable = () => {
    if (!tableRows.length) return;
    const parseCells = (row) =>
      row
        .replace(/^\|/, "")
        .replace(/\|$/, "")
        .split("|")
        .map((c) => c.trim());

    const isSeparator = (row) => /^\|?[\s:-]+\|[\s|:-]*$/.test(row);
    const headerCells = parseCells(tableRows[0]);
    const bodyLines = tableRows.slice(1).filter((r) => !isSeparator(r));

    html += `<div class="table-wrap" style="margin: 10px 0;"><table class="data-table"><thead><tr>`;
    html += headerCells.map((c) => `<th>${formatInline(c)}</th>`).join("");
    html += `</tr></thead><tbody>`;
    for (const row of bodyLines) {
      const cells = parseCells(row);
      html += `<tr>${cells.map((c) => `<td>${formatInline(c)}</td>`).join("")}</tr>`;
    }
    html += `</tbody></table></div>`;
    tableRows = [];
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();

    if (/^\|.+\|$/.test(line)) {
      flushList();
      tableRows.push(line);
      continue;
    } else {
      flushTable();
    }

    if (!line) {
      flushList();
      continue;
    }

    if (/^[-*_]{3,}$/.test(line)) {
      flushList();
      html += `<hr style="border:none;border-top:1px solid var(--border);margin:10px 0;" />`;
      continue;
    }

    const formatted = formatInline(line);
    if (/^[-*•]\s+/.test(line)) {
      if (!inList) {
        html += "<ul>";
        inList = true;
      }
      html += `<li>${formatted.replace(/^[-*•]\s+/, "")}</li>`;
    } else if (/^#{1,3}\s+/.test(line)) {
      flushList();
      html += `<p style="margin-top:8px;"><strong>${formatted.replace(/^#{1,3}\s+/, "")}</strong></p>`;
    } else {
      flushList();
      html += `<p>${formatted}</p>`;
    }
  }

  flushList();
  flushTable();
  return html || "<p>No answer returned.</p>";
}

async function fetchJson(url, options = {}) {
  const generation = workspaceGeneration;
  const res = await fetch(url, { credentials: "include", cache: "no-store", ...options });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    const detail = data?.detail || `HTTP ${res.status}`;
    let message = typeof detail === "string" ? detail : JSON.stringify(detail);
    if (res.status === 429 && res.headers.get("Retry-After")) message += ` Try again in ${res.headers.get("Retry-After")} seconds.`;
    const error = new Error(message);
    error.status = res.status;
    if (res.status === 401 && generation === workspaceGeneration && sessionState?.auth_required && sessionState.authenticated && !url.endsWith("/auth/login")) {
      applySession({ ...sessionState, authenticated: false, workspaces: [] });
      document.getElementById("login-status").textContent = "Your session has expired. Please sign in again.";
    }
    throw error;
  }
  return data;
}

function updateControls() {
  const unavailable = !workspaceId;
  document.getElementById("workspace-select").disabled = unavailable || chatBusy || uploadBusy;
  document.getElementById("send-btn").disabled = unavailable || chatBusy;
  document.getElementById("question-input").disabled = unavailable;
  document.getElementById("dataset-upload-btn").disabled = unavailable || uploadBusy;
  document.getElementById("kb-upload-btn").disabled = unavailable || uploadBusy;
  document.getElementById("dataset-file").disabled = unavailable || uploadBusy;
  document.getElementById("kb-file").disabled = unavailable || uploadBusy;
  document.querySelectorAll(".prompt-chip").forEach(button => { button.disabled = unavailable || chatBusy; });
}

function clearWorkspace() {
  workspaceGeneration += 1;
  for (const chart of chartInstances.values()) chart.destroy();
  chartInstances.clear();
  document.querySelectorAll("#chat-messages .msg").forEach(element => element.remove());
  for (const id of ["datasets-list", "kb-list"]) document.getElementById(id).textContent = "";
  for (const id of ["dataset-count", "kb-count"]) document.getElementById(id).textContent = "0";
  for (const id of ["dataset-status", "kb-status"]) document.getElementById(id).textContent = "";
  for (const id of ["dataset-file", "kb-file", "question-input"]) document.getElementById(id).value = "";
  chatBusy = false;
  uploadBusy = false;
}

function applySession(session) {
  clearWorkspace();
  sessionState = session;
  const select = document.getElementById("workspace-select");
  select.replaceChildren();
  for (const workspace of session.workspaces || []) {
    const option = document.createElement("option");
    option.value = workspace;
    option.textContent = workspace;
    select.appendChild(option);
  }
  workspaceId = session.authenticated ? session.workspaces?.[0] || null : null;
  document.getElementById("auth-panel").hidden = !session.auth_required || session.authenticated;
  document.getElementById("logout-btn").hidden = !session.auth_required || !session.authenticated;
  document.getElementById("session-label").textContent = session.username || (session.auth_required ? "Signed out" : "Local demo");
  updateControls();
  if (workspaceId) {
    loadDatasets();
    loadKBDocuments();
  }
}

async function initializeSession() {
  updateControls();
  try {
    let session;
    try {
      session = await fetchJson(`${API_BASE}/session`);
      if (typeof session?.auth_required !== "boolean") throw new Error("Invalid session response");
    } catch (error) {
      if (configuredBase || !["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname)) throw error;
      // Local Python static-server development has no reverse proxy.
      API_BASE = `${window.location.protocol}//${window.location.hostname}:8000/api`;
      session = await fetchJson(`${API_BASE}/session`);
    }
    applySession(session);
  } catch {
    document.getElementById("session-label").textContent = "Gateway unavailable";
  }
  checkHealth();
}

function workspaceQuery() {
  return `workspace_id=${encodeURIComponent(workspaceId)}`;
}

async function checkHealth() {
  const bar = document.getElementById("health-bar");
  const text = document.getElementById("health-text");
  const modelPill = document.getElementById("model-pill");

  try {
    const data = await fetchJson(`${API_BASE}/health`);
    const ai = data.ai_service || {};
    if (ai.status === "ok" && ai.gemini_configured) {
      bar.className = "health-bar status-ok";
      text.textContent = "Backend & AI Service ready";
      modelPill.innerHTML = `Model: <strong>${escapeHtml(ai.model || "gemini")}</strong>`;
    } else if (ai.status === "ok") {
      bar.className = "health-bar status-warn";
      text.textContent = "Services up — GEMINI_API_KEY missing in .env";
      modelPill.innerHTML = `Model: <strong>${escapeHtml(ai.model || "unconfigured")}</strong>`;
    } else {
      bar.className = "health-bar status-error";
      text.textContent = "Backend up, AI Service unreachable (port 8001)";
    }
  } catch (err) {
    bar.className = "health-bar status-error";
    text.textContent = "Cannot reach Backend Gateway (port 8000)";
  }
}

async function loadDatasets() {
  if (!workspaceId) return;
  const generation = workspaceGeneration;
  const container = document.getElementById("datasets-list");
  const badge = document.getElementById("dataset-count");
  try {
    const datasets = await fetchJson(`${API_BASE}/datasets?${workspaceQuery()}`);
    if (generation !== workspaceGeneration) return;
    badge.textContent = String(datasets.length);

    if (!datasets.length) {
      container.innerHTML = `<div class="empty-hint">No datasets uploaded yet.</div>`;
      return;
    }

    container.innerHTML = datasets
      .map((ds) => {
        const colsHtml = (ds.columns || [])
          .map(
            (c) => `
              <div class="col-row">
                <span>${escapeHtml(c.name)}${c.original_name && c.original_name !== c.name ? `<small class="column-original">${escapeHtml(c.original_name)}</small>` : ""}</span>
                <span class="col-type">${escapeHtml(c.semantic_type)} (${escapeHtml(c.sqlite_type)})</span>
                ${(c.warnings || []).map(warning => `<small class="column-warning" dir="auto">${escapeHtml(warning)}</small>`).join("")}
              </div>
            `
          )
          .join("");

        return `
          <div class="item-card">
            <div class="item-card-header">
              <span class="item-title">${escapeHtml(ds.table_name)}</span>
              <span class="badge">${escapeHtml(ds.row_count)} rows</span>
            </div>
            <div class="item-meta">File: ${escapeHtml(ds.original_filename)} · ${escapeHtml(ds.status)}</div>
            <details class="schema-details">
              <summary>Inspect schema (${(ds.columns || []).length} columns)</summary>
              <div class="col-list">${colsHtml}</div>
            </details>
          </div>
        `;
      })
      .join("");
  } catch (err) {
    if (generation === workspaceGeneration) container.innerHTML = `<div class="empty-hint">Failed to load datasets: ${escapeHtml(err.message)}</div>`;
  }
}

async function loadKBDocuments() {
  if (!workspaceId) return;
  const generation = workspaceGeneration;
  const container = document.getElementById("kb-list");
  const badge = document.getElementById("kb-count");
  try {
    const docs = await fetchJson(`${API_BASE}/kb/documents?${workspaceQuery()}`);
    if (generation !== workspaceGeneration) return;
    badge.textContent = String(docs.length);

    if (!docs.length) {
      container.innerHTML = `<div class="empty-hint">No business documents uploaded yet.</div>`;
      return;
    }

    container.innerHTML = docs
      .map(
        (doc) => `
          <div class="item-card">
            <div class="item-card-header">
              <span class="item-title">${escapeHtml(doc.filename)}</span>
              <span class="badge">${escapeHtml(doc.chunk_count)} chunks</span>
            </div>
            <div class="item-meta">Type: ${escapeHtml(doc.file_type.toUpperCase())} · ${escapeHtml(doc.char_count)} chars · ${escapeHtml(doc.status)}</div>
          </div>
        `
      )
      .join("");
  } catch (err) {
    if (generation === workspaceGeneration) container.innerHTML = `<div class="empty-hint">Failed to load documents: ${escapeHtml(err.message)}</div>`;
  }
}

function appendUserMessage(question) {
  const list = document.getElementById("chat-messages");
  const div = document.createElement("div");
  div.className = "msg msg-user";
  div.setAttribute("dir", "auto");
  div.textContent = question;
  list.appendChild(div);
  list.scrollTop = list.scrollHeight;
}

function appendLoadingMessage() {
  const list = document.getElementById("chat-messages");
  const div = document.createElement("div");
  div.className = "msg msg-ai";
  div.innerHTML = `
    <div><span class="spinner"></span><strong>ReAct Agent is working...</strong> Inspecting Knowledge Base, schema, SQL validation, and charts.</div>
  `;
  list.appendChild(div);
  list.scrollTop = list.scrollHeight;
  return div;
}

function buildTableHtml(table) {
  if (!table || !table.columns || !table.columns.length) return "";
  const headers = table.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
  const rowsHtml = (table.rows || [])
    .map((r) => {
      const cells = table.columns
        .map((c) => {
          const val = r[c];
          return `<td>${val === null || val === undefined ? "—" : escapeHtml(val)}</td>`;
        })
        .join("");
      return `<tr>${cells}</tr>`;
    })
    .join("");

  const truncNote = table.truncated ? " (may be capped at row limit)" : table.result_limited ? " (limited query result)" : "";
  return `
    <details class="detail-block" open>
      <summary>Query Results (${table.row_count} row${table.row_count === 1 ? "" : "s"}${truncNote})</summary>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr>${headers}</tr></thead>
          <tbody>${rowsHtml || `<tr><td colspan="${table.columns.length}">No rows returned.</td></tr>`}</tbody>
        </table>
      </div>
    </details>
  `;
}

function buildSqlHtml(sql) {
  if (!sql) return "";
  const sqlId = `sql-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
  return `
    <details class="detail-block">
      <summary>Generated SQL (Validated via SQLGlot)</summary>
      <div class="sql-body">
        <button type="button" class="copy-sql-btn" data-copy-target="${sqlId}">Copy</button>
        <pre id="${sqlId}">${escapeHtml(sql)}</pre>
      </div>
    </details>
  `;
}

function buildTraceHtml(trace) {
  if (!trace || !trace.length) return "";
  const items = trace
    .map((step) => {
      const errClass = step.status === "error" ? "error" : "";
      const argsStr = JSON.stringify(step.arguments || {}, null, 2);
      return `
        <div class="trace-item ${errClass}">
          <div class="trace-head">
            <span class="trace-tool">Step ${step.step}: ${escapeHtml(step.tool_name)}</span>
            <span class="badge">${escapeHtml(step.status)} · ${step.duration_ms} ms</span>
          </div>
          ${argsStr !== "{}" ? `<div class="trace-args">${escapeHtml(argsStr)}</div>` : ""}
          <div class="trace-obs">${escapeHtml(step.observation_summary)}</div>
        </div>
      `;
    })
    .join("");

  return `
    <details class="detail-block">
      <summary>Execution Trace (${trace.length} tool call${trace.length === 1 ? "" : "s"})</summary>
      <div class="trace-list">${items}</div>
    </details>
  `;
}

function renderAIResponse(targetEl, data) {
  let chartCanvasId = null;
  let chartHtml = "";

  if (data.chart) {
    chartCounter += 1;
    chartCanvasId = `analytics-chart-${chartCounter}`;
    chartHtml = `
      <div class="chart-card">
        <div class="chart-toolbar">
          <span>Visualization (${escapeHtml(data.chart.type || "chart")})</span>
          <button type="button" class="btn btn-ghost btn-sm" data-download-chart="${chartCanvasId}">Download PNG</button>
        </div>
        <div class="chart-canvas-wrap">
          <canvas id="${chartCanvasId}"></canvas>
        </div>
      </div>
    `;
  }

  const pills = [];
  const warnings = data.verification?.warnings || [];
  if (data.verification) {
    const isOk = data.verification.grounded;
    pills.push(
      `<span class="meta-pill ${isOk ? "verified" : "review"}">${isOk ? "✓ Grounded" : "⚠ Needs Review"}</span>`
    );
  }
  if (typeof data.latency_ms === "number") {
    pills.push(`<span class="meta-pill">Latency: ${(data.latency_ms / 1000).toFixed(2)}s</span>`);
  }
  if (data.token_usage && data.token_usage.total_tokens !== null) {
    pills.push(
      `<span class="meta-pill">Tokens: ${data.token_usage.total_tokens} (in: ${data.token_usage.prompt_tokens}, out: ${data.token_usage.candidates_tokens})</span>`
    );
  } else {
    pills.push(`<span class="meta-pill">Tokens: n/a</span>`);
  }

  targetEl.innerHTML = `
    <div class="ai-answer" dir="auto">${renderSimpleMarkdown(data.answer)}</div>
    ${chartHtml}
    ${buildTableHtml(data.table)}
    ${buildSqlHtml(data.sql)}
    ${buildTraceHtml(data.trace)}
    ${warnings.length ? `<div class="verification-warnings"><strong>Verification warnings</strong><ul>${warnings.map(warning => `<li dir="auto">${escapeHtml(warning)}</li>`).join("")}</ul></div>` : ""}
    <div class="meta-strip">${pills.join("")}</div>
  `;

  // Render Chart.js instance if chart config is present
  if (chartCanvasId && data.chart) {
    const canvas = document.getElementById(chartCanvasId);
    if (typeof window.Chart === "function" && canvas) {
      try {
        const chart = new window.Chart(canvas.getContext("2d"), data.chart);
        chartInstances.set(chartCanvasId, chart);
      } catch {
        canvas.parentElement.textContent = "Chart could not be rendered. The query results are available below.";
      }
    } else if (canvas) {
      canvas.parentElement.innerHTML =
        `<div class="empty-hint">Chart.js library failed to load (check internet connection). Raw chart data is available in the table below.</div>`;
    }
  }

  // Bind Copy SQL buttons
  targetEl.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pre = document.getElementById(btn.getAttribute("data-copy-target"));
      if (!pre) return;
      try {
        await navigator.clipboard.writeText(pre.textContent);
        btn.textContent = "Copied!";
        setTimeout(() => (btn.textContent = "Copy"), 1500);
      } catch {
        btn.textContent = "Failed";
      }
    });
  });

  // Bind Download PNG button
  targetEl.querySelectorAll("[data-download-chart]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const canvas = document.getElementById(btn.getAttribute("data-download-chart"));
      if (!canvas) return;
      const link = document.createElement("a");
      link.download = `analytics-chart-${Date.now()}.png`;
      link.href = canvas.toDataURL("image/png");
      link.click();
    });
  });

  const list = document.getElementById("chat-messages");
  list.scrollTop = list.scrollHeight;
}

async function handleUpload(event, kind) {
  event.preventDefault();
  if (!workspaceId || uploadBusy) return;
  const isDataset = kind === "dataset";
  const input = document.getElementById(`${kind}-file`);
  const statusEl = document.getElementById(`${kind}-status`);
  if (!input.files.length) return;
  const file = input.files[0];
  const extension = file.name.split(".").pop().toLowerCase();
  const allowed = isDataset ? ["csv", "xlsx"] : ["pdf", "md", "txt"];
  if (!allowed.includes(extension)) {
    statusEl.className = "status-msg err";
    statusEl.textContent = `Unsupported file format. Choose ${allowed.join(", ")}.`;
    return;
  }
  const maxSize = (sessionState?.max_upload_size_mb || 20) * 1024 * 1024;
  if (file.size === 0 || file.size > maxSize) {
    statusEl.className = "status-msg err";
    statusEl.textContent = `Choose a non-empty file up to ${maxSize / 1024 / 1024} MB.`;
    return;
  }
  const generation = workspaceGeneration;
  const formData = new FormData();
  formData.append("file", file);
  formData.append("workspace_id", workspaceId);
  uploadBusy = true;
  updateControls();
  statusEl.className = "status-msg";
  statusEl.textContent = isDataset ? "Uploading and importing into SQLite..." : "Extracting text and indexing documents...";
  try {
    const res = await fetchJson(`${API_BASE}/${isDataset ? "datasets" : "kb"}/upload`, {
      method: "POST",
      body: formData,
    });
    if (generation !== workspaceGeneration) return;
    statusEl.className = "status-msg ok";
    const warningCount = (res.columns || []).reduce((sum, column) => sum + (column.warnings || []).length, 0);
    statusEl.textContent = isDataset ? `Imported '${res.table_name}' (${res.row_count} rows).${warningCount ? ` ${warningCount} data quality warning(s).` : ""}` : `Indexed '${res.filename}' (${res.chunk_count} chunks).`;
    input.value = "";
    if (isDataset) await loadDatasets(); else await loadKBDocuments();
  } catch (err) {
    if (generation === workspaceGeneration) {
      statusEl.className = "status-msg err";
      statusEl.textContent = `Error: ${err.message}`;
    }
  } finally {
    if (generation === workspaceGeneration) {
      uploadBusy = false;
      updateControls();
    }
  }
}

async function submitQuestion(questionText) {
  const input = document.getElementById("question-input");
  const question = questionText.trim();
  if (!question || question.length > 2000 || !workspaceId || chatBusy) return;
  const generation = workspaceGeneration;

  appendUserMessage(question);
  input.value = "";
  chatBusy = true;
  updateControls();
  const loadingEl = appendLoadingMessage();

  try {
    const data = await fetchJson(`${API_BASE}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, workspace_id: workspaceId }),
    });
    if (generation === workspaceGeneration) renderAIResponse(loadingEl, data);
  } catch (err) {
    if (generation === workspaceGeneration) loadingEl.innerHTML = `<div class="status-msg err"><strong>Request failed:</strong> ${escapeHtml(err.message)}</div>`;
  } finally {
    if (generation === workspaceGeneration) {
      chatBusy = false;
      updateControls();
      input.focus();
    }
  }
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("dataset-upload-form").addEventListener("submit", event => handleUpload(event, "dataset"));
  document.getElementById("kb-upload-form").addEventListener("submit", event => handleUpload(event, "kb"));
  document.getElementById("refresh-btn").addEventListener("click", () => {
    if (!sessionState) initializeSession();
    else { checkHealth(); loadDatasets(); loadKBDocuments(); }
  });
  document.getElementById("workspace-select").addEventListener("change", event => {
    if (chatBusy || uploadBusy) return;
    clearWorkspace();
    workspaceId = event.target.value;
    updateControls();
    loadDatasets();
    loadKBDocuments();
  });
  document.getElementById("login-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = document.getElementById("login-btn");
    const status = document.getElementById("login-status");
    const password = document.getElementById("login-password");
    button.disabled = true;
    status.textContent = "Signing in…";
    try {
      const session = await fetchJson(`${API_BASE}/auth/login`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: document.getElementById("login-username").value, password: password.value }),
      });
      applySession(session);
      status.textContent = "";
    } catch (error) {
      status.className = "status-msg err";
      status.textContent = error.message;
    } finally {
      password.value = "";
      button.disabled = false;
    }
  });
  document.getElementById("logout-btn").addEventListener("click", async () => {
    try {
      await fetchJson(`${API_BASE}/auth/logout`, { method: "POST" });
      applySession({ ...sessionState, username: null, authenticated: false, workspaces: [] });
    } catch (error) {
      document.getElementById("session-label").textContent = error.message;
    }
  });

  const chatForm = document.getElementById("chat-form");
  const input = document.getElementById("question-input");

  chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitQuestion(input.value);
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      submitQuestion(input.value);
    }
  });

  document.querySelectorAll(".prompt-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const q = chip.getAttribute("data-prompt");
      if (q) submitQuestion(q);
    });
  });

  initializeSession();
});
