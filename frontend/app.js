const configuredBase = document.querySelector('meta[name="analytics-api-base"]')?.content.trim();
let API_BASE = (configuredBase || "/api").replace(/\/$/, "");
let workspaceId = null;
let sessionState = null;
let workspaceGeneration = 0;
let chatBusy = false;
let uploadBusy = false;
const chartInstances = new Map();

let chartCounter = 0;
const pages = {
  overview: t("نمای کلی"),
  sales: t("فروش"),
  finance: t("مالی"),
  customers: t("مشتریان"),
  products: t("محصولات"),
  analyst: t("دستیار هوشمند"),
  datasets: t("منابع داده"),
  knowledge: t("دانش کسب‌وکار"),
  settings: t("تنظیمات"),
};

function showPage() {
  const requested = window.location.hash.slice(1);
  if (requested === "main-content") return;
  const page = Object.hasOwn(pages, requested) ? requested : "overview";
  const sectionPage = dashboardPages.includes(page) ? "overview" : page;
  document.querySelectorAll(".page").forEach(section => {
    section.hidden = section.id !== `page-${sectionPage}`;
  });
  document.querySelectorAll("[data-page-link]").forEach(link => {
    if (link.dataset.pageLink === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  document.getElementById("page-label").textContent = pages[page];
  document.title = `${pages[page]} | Glance`;
  document.getElementById("main-nav").classList.remove("is-open");
  document.getElementById("menu-toggle").setAttribute("aria-expanded", "false");
  if (page === "datasets" && workspaceId) loadSources();
  dashboardPageChanged(page);
  if (page === "analyst") requestAnimationFrame(() => {
    for (const chart of chartInstances.values()) chart.resize();
  });
}

function updateCount(kind, count) {
  document.getElementById(`${kind}-count`).textContent = Number(count).toLocaleString(uiLocale);
  document.getElementById(`analyst-${kind}-count`).textContent = Number(count).toLocaleString(uiLocale);
  document.getElementById(`analyst-${kind}-label`).textContent = kind === "dataset" ? t("جدول داده") : t("سند");
}

function updateWorkspaceLabel() {
  document.getElementById("sidebar-workspace").textContent = workspaceId || t("کسب‌وکاری انتخاب نشده");
  document.getElementById("settings-workspace").textContent = workspaceId || "—";
}

function updateFileName(kind) {
  const file = document.getElementById(`${kind}-file`).files[0];
  document.getElementById(`${kind}-file-name`).textContent = file
    ? `${file.name} (${Math.max(1, Math.ceil(file.size / 1024))} KB)`
    : t("فایلی انتخاب نشده");
}

function setUploadFile(kind) {
  updateFileName(kind);
  const status = document.getElementById(`${kind}-status`);
  status.textContent = "";
  status.className = "status-msg";
  updateControls();
}

function setupUpload(kind) {
  const input = document.getElementById(`${kind}-file`);
  const zone = document.querySelector(`[data-drop-zone="${kind}"]`);
  input.addEventListener("change", () => setUploadFile(kind));
  zone.addEventListener("dragover", event => {
    event.preventDefault();
    if (!input.disabled) zone.classList.add("is-dragging");
  });
  zone.addEventListener("dragleave", event => {
    if (!zone.contains(event.relatedTarget)) zone.classList.remove("is-dragging");
  });
  zone.addEventListener("drop", event => {
    event.preventDefault();
    zone.classList.remove("is-dragging");
    if (input.disabled || !event.dataTransfer.files.length) return;
    if (event.dataTransfer.files.length !== 1) {
      const status = document.getElementById(`${kind}-status`);
      status.className = "status-msg err";
      status.textContent = t("هر بار فقط یک فایل انتخاب کنید.");
      return;
    }
    input.files = event.dataTransfer.files;
    setUploadFile(kind);
  });
  document.getElementById(`${kind}-upload-form`).addEventListener("submit", event => handleUpload(event, kind));
}

function filterLibrary(kind) {
  const container = document.getElementById(kind === "dataset" ? "datasets-list" : "kb-list");
  const term = document.getElementById(`${kind}-search`).value.trim().toLowerCase();
  const rows = Array.from(container.querySelectorAll("[data-search]"));
  let visible = 0;
  for (const row of rows) {
    const matches = row.dataset.search.toLowerCase().includes(term);
    row.hidden = !matches;
    if (matches) visible += 1;
    const toggle = row.querySelector(".schema-toggle");
    if (toggle) document.getElementById(toggle.getAttribute("aria-controls")).hidden =
      !matches || toggle.getAttribute("aria-expanded") === "false";
  }
  const empty = container.querySelector(".search-empty");
  if (empty) empty.hidden = visible > 0;
}

function statusHtml(status) {
  const normalized = String(status || t("نامشخص")).toLowerCase();
  const style = ["ready", "indexed", "imported", "success", "ok"].includes(normalized) ? "ready"
    : ["failed", "error"].includes(normalized) ? "error" : "warning";
  const labels = { ready: t("آماده"), indexed: t("ثبت شده"), imported: t("وارد شده"), success: t("موفق"), ok: t("فعال"), failed: t("ناموفق"), error: t("خطا") };
  return `<span class="item-status ${style}">${escapeHtml(labels[normalized] || t("نامشخص"))}</span>`;
}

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
  return html || `<p>${t("پاسخی دریافت نشد.")}</p>`;
}

async function fetchJson(url, options = {}) {
  const generation = workspaceGeneration;
  let res;
  try { res = await fetch(url, { credentials: "include", cache: "no-store", ...options }); }
  catch { throw new Error(t("ارتباط با سرویس برقرار نشد. دوباره تلاش کنید.")); }
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    const detail = data?.detail || `HTTP ${res.status}`;
    let message = typeof detail === "string" ? detail : detail?.message || t("اطلاعات واردشده معتبر نیست.");
    if (!/[\u0600-\u06ff]/.test(message)) message = ({ 401: t("نام کاربری یا رمز عبور معتبر نیست یا نشست منقضی شده است."), 403: t("دسترسی به این کسب‌وکار مجاز نیست."), 404: t("اطلاعات موردنظر پیدا نشد."), 413: t("حجم فایل بیش از حد مجاز است."), 429: t("درخواست‌های زیادی ثبت شده است. کمی بعد تلاش کنید."), 502: t("ارتباط با سرویس برقرار نیست."), 503: t("سرویس موقتاً در دسترس نیست."), 504: t("پردازش طول کشید. دوباره تلاش کنید.") })[res.status] || t("درخواست ناموفق بود. ورودی‌ها را بررسی کنید و دوباره تلاش کنید.");
    if (res.status === 429 && res.headers.get("Retry-After")) message += ` ${res.headers.get("Retry-After")} ${t("ثانیه بعد دوباره تلاش کنید.")}`;
    const error = new Error(t(message));
    error.status = res.status;
    error.detail = detail;
    if (res.status === 401 && generation === workspaceGeneration && sessionState?.auth_required && sessionState.authenticated && !url.endsWith("/auth/login")) {
      applySession({ ...sessionState, authenticated: false, workspaces: [] });
      document.getElementById("login-status").textContent = t("نشست شما منقضی شده است. دوباره وارد شوید.");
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
  for (const kind of ["kb"]) {
    const input = document.getElementById(`${kind}-file`);
    input.disabled = unavailable || uploadBusy;
    document.getElementById(`${kind}-upload-btn`).disabled = unavailable || uploadBusy || !input.files.length;
  }
  document.getElementById("add-source").disabled = unavailable || uploadBusy || Boolean(wizard);
  document.querySelectorAll("[data-language-select]").forEach(control => { control.disabled = chatBusy || uploadBusy || Boolean(wizard); });
  document.querySelectorAll(".prompt-chip").forEach(button => { button.disabled = unavailable || chatBusy; });
}

function clearWorkspace() {
  workspaceGeneration += 1;
  for (const chart of chartInstances.values()) chart.destroy();
  chartInstances.clear();
  document.querySelectorAll("#chat-messages .msg").forEach(element => element.remove());
  document.getElementById("welcome-card").hidden = false;
  for (const id of ["datasets-list", "kb-list"]) document.getElementById(id).innerHTML = `<p class="empty-hint">${t("برای مشاهده فایل‌ها وارد محیط کسب‌وکار شوید.")}</p>`;
  for (const kind of ["dataset", "kb"]) {
    updateCount(kind, 0);
    document.getElementById(`${kind}-search`).value = "";
    const status = document.getElementById(`${kind}-status`);
    if (status) { status.textContent = ""; status.className = "status-msg"; }
  }
  for (const id of ["kb-file", "question-input"]) document.getElementById(id).value = "";
  chatBusy = false;
  uploadBusy = false;
  updateFileName("kb");
  resetSources();
  resetDashboard();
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
  const previousWorkspace = sessionStorage.getItem("glance-language-workspace");
  const previousDashboard = sessionStorage.getItem("glance-language-dashboard");
  sessionStorage.removeItem("glance-language-workspace");
  sessionStorage.removeItem("glance-language-dashboard");
  workspaceId = session.authenticated ? (session.workspaces?.includes(previousWorkspace) ? previousWorkspace : session.workspaces?.[0] || null) : null;
  if (workspaceId) select.value = workspaceId;
  if (workspaceId && workspaceId === previousWorkspace && previousDashboard) {
    try {
      const state = JSON.parse(previousDashboard);
      dashQuery = state.query || {};
      dashSelected = state.selected || null;
      dashComparison = state.comparison !== false;
      dashChartType = state.chartType === "bar" ? "bar" : "line";
      dashDimension = state.dimension || null;
    } catch { /* An invalid saved view falls back to the default dashboard. */ }
  }
  const signInRequired = session.auth_required && !session.authenticated;
  document.getElementById("auth-panel").hidden = !signInRequired;
  document.querySelector(".app-shell").inert = signInRequired;
  document.getElementById("logout-btn").hidden = !session.auth_required || !session.authenticated;
  document.getElementById("session-label").textContent = session.username || (session.auth_required ? t("خارج شده") : t("نسخه آزمایشی محلی"));
  document.getElementById("settings-account").textContent = document.getElementById("session-label").textContent;
  updateWorkspaceLabel();
  document.querySelectorAll("[data-upload-limit]").forEach(element => {
    element.textContent = Number(session.max_upload_size_mb || 20).toLocaleString(uiLocale);
  });
  updateControls();
  if (signInRequired) document.getElementById("login-username").focus();
  if (workspaceId) {
    loadDatasets();
    loadKBDocuments();
    loadSources();
    refreshDashboard();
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
    document.getElementById("session-label").textContent = t("ارتباط با سرویس برقرار نیست");
    document.getElementById("settings-account").textContent = t("ارتباط با سرویس برقرار نیست");
    updateWorkspaceLabel();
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
      text.textContent = t("سرویس‌ها آماده‌اند");
      modelPill.textContent = ai.model || "gemini";
    } else if (ai.status === "ok") {
      bar.className = "health-bar status-warn";
      text.textContent = t("سرویس‌ها فعال‌اند، کلید Gemini تنظیم نشده است");
      modelPill.textContent = ai.model || t("تنظیم نشده");
    } else {
      bar.className = "health-bar status-error";
      text.textContent = t("سرویس تحلیل در دسترس نیست");
      modelPill.textContent = t("در دسترس نیست");
    }
  } catch (err) {
    bar.className = "health-bar status-error";
    text.textContent = t("ارتباط با سرویس برقرار نیست");
    modelPill.textContent = t("در دسترس نیست");
  }
}

async function loadDatasets() {
  if (!workspaceId) return;
  const generation = workspaceGeneration;
  const container = document.getElementById("datasets-list");
  try {
    const datasets = await fetchJson(`${API_BASE}/datasets?${workspaceQuery()}`);
    if (generation !== workspaceGeneration) return;
    updateCount("dataset", datasets.length);
    dashboardDataChanged(datasets);

    if (!datasets.length) {
      container.innerHTML = `<p class="empty-hint">${t("هنوز جدول داده‌ای وارد نشده است. منبع داده اضافه کنید.")}</p>`;
      return;
    }

    const rows = datasets
      .map((ds, index) => {
        const colsHtml = (ds.columns || [])
          .map(
            (c) => `
              <div class="col-row">
                <span>${escapeHtml(c.name)}${c.original_name && c.original_name !== c.name ? `<small class="column-original">${escapeHtml(c.original_name)}</small>` : ""}</span>
                <span class="col-type">${escapeHtml(typeLabels[c.semantic_type] || c.semantic_type)}${c.currency_unit === "rial" ? t(" (ریال)") : ""}</span>
                ${(c.warnings || []).map(warning => `<small class="column-warning" dir="auto">${escapeHtml(localizedServiceMessage(warning))}</small>`).join("")}
              </div>
            `
          )
          .join("");

        const warnings = (ds.columns || []).reduce((sum, column) => sum + (column.warnings || []).length, 0);
        const schemaId = `dataset-schema-${index}`;
        return `
          <tr data-search="${escapeHtml([ds.original_filename, ds.table_name, ds.dataset_name, ds.status].join(" "))}">
            <td><span class="item-title" dir="auto">${escapeHtml(ds.original_filename)}</span>
              <span class="item-meta" dir="auto">${escapeHtml(ds.table_name)}</span></td>
            <td class="number-cell">${escapeHtml(ds.row_count.toLocaleString())}</td>
            <td class="number-cell">${(ds.columns || []).length}</td>
            <td>${statusHtml(ds.status)}${warnings ? `<span class="column-warning">${warnings} ${t("هشدار کیفیت داده")}</span>` : ""}</td>
            <td><button type="button" class="schema-toggle" aria-expanded="false" aria-controls="${schemaId}">${t("مشاهده ستون‌ها")}</button></td>
          </tr>
          <tr id="${schemaId}" class="schema-row" hidden><td colspan="5">
            <p class="schema-heading" dir="auto">${escapeHtml(ds.table_name)} · ${t("جزئیات ستون‌ها")}</p>
            <div class="col-list">${colsHtml || `<p class="empty-hint">${t("ستونی گزارش نشده است.")}</p>`}</div>
          </td></tr>
        `;
      })
      .join("");
    container.innerHTML = `
      <div class="library-table-wrap"><table class="library-table" aria-label="${t("جدول‌های واردشده")}">
        <thead><tr><th scope="col">${t("جدول")}</th><th scope="col">${t("سطر")}</th><th scope="col">${t("ستون")}</th><th scope="col">${t("وضعیت")}</th><th scope="col">${t("جزئیات")}</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <p class="empty-hint search-empty" role="status" hidden>${t("جدولی مطابق جستجو یافت نشد.")}</p>
    `;
    container.querySelectorAll(".schema-toggle").forEach(button => {
      button.addEventListener("click", () => {
        const expanded = button.getAttribute("aria-expanded") === "true";
        button.setAttribute("aria-expanded", String(!expanded));
        button.textContent = expanded ? t("مشاهده ستون‌ها") : t("پنهان کردن ستون‌ها");
        document.getElementById(button.getAttribute("aria-controls")).hidden = expanded;
      });
    });
    filterLibrary("dataset");
  } catch (err) {
    if (generation === workspaceGeneration) container.innerHTML = `<div class="empty-hint">${t("دریافت جدول‌ها ناموفق بود.")} ${escapeHtml(err.message)}</div>`;
  }
}

async function loadKBDocuments() {
  if (!workspaceId) return;
  const generation = workspaceGeneration;
  const container = document.getElementById("kb-list");
  try {
    const docs = await fetchJson(`${API_BASE}/kb/documents?${workspaceQuery()}`);
    if (generation !== workspaceGeneration) return;
    updateCount("kb", docs.length);

    if (!docs.length) {
      container.innerHTML = `<p class="empty-hint">${t("هنوز سندی ثبت نشده است. یک سند کسب‌وکار اضافه کنید.")}</p>`;
      return;
    }

    const rows = docs
      .map(
        (doc) => `
          <tr data-search="${escapeHtml([doc.filename, doc.file_type, doc.status].join(" "))}">
            <td><span class="item-title" dir="auto">${escapeHtml(doc.filename)}</span></td>
            <td>${escapeHtml(doc.file_type.toUpperCase())}</td>
            <td class="number-cell">${escapeHtml(doc.chunk_count.toLocaleString())}</td>
            <td class="number-cell">${escapeHtml(doc.char_count.toLocaleString())}</td>
            <td>${statusHtml(doc.status)}</td>
          </tr>
        `
      )
      .join("");
    container.innerHTML = `
      <div class="library-table-wrap"><table class="library-table" aria-label="${t("اسناد کسب‌وکار")}">
        <thead><tr><th scope="col">${t("سند")}</th><th scope="col">${t("نوع")}</th><th scope="col">${t("بخش‌های ثبت شده")}</th><th scope="col">${t("تعداد نویسه")}</th><th scope="col">${t("وضعیت")}</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <p class="empty-hint search-empty" role="status" hidden>${t("سندی مطابق جستجو یافت نشد.")}</p>
    `;
    filterLibrary("kb");
  } catch (err) {
    if (generation === workspaceGeneration) container.innerHTML = `<div class="empty-hint">${t("دریافت اسناد ناموفق بود.")} ${escapeHtml(err.message)}</div>`;
  }
}

function appendUserMessage(question) {
  const list = document.getElementById("chat-messages");
  const div = document.createElement("div");
  document.getElementById("welcome-card").hidden = true;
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
    <div role="status"><span class="spinner"></span><strong>${t("در حال تحلیل سؤال…")}</strong><p class="item-meta">${t("در حال بررسی داده‌ها و اسناد کسب‌وکار.")}</p></div>
  `;
  list.appendChild(div);
  list.scrollTop = list.scrollHeight;
  return div;
}

function buildTableHtml(table) {
  if (!table || !table.columns || !table.columns.length) return "";
  const headers = table.columns.map((c) => `<th scope="col" dir="auto">${escapeHtml(c)}</th>`).join("");
  const rowsHtml = (table.rows || [])
    .map((r) => {
      const cells = table.columns
        .map((c) => {
          const val = r[c];
          return `<td dir="auto">${val === null || val === undefined ? "—" : escapeHtml(val)}</td>`;
        })
        .join("");
      return `<tr>${cells}</tr>`;
    })
    .join("");

  const truncNote = table.truncated ? t(" (محدودیت تعداد سطر)") : table.result_limited ? t(" (نتیجه محدود)") : "";
  return `
    <details class="detail-block" open>
      <summary>${t("نتایج (")}${faNumber(table.row_count)} ${t("سطر")}${truncNote})</summary>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr>${headers}</tr></thead>
          <tbody>${rowsHtml || `<tr><td colspan="${table.columns.length}">${t("سطری دریافت نشد.")}</td></tr>`}</tbody>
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
      <summary>${t("دستور")} SQL ${t("اعتبارسنجی‌شده")}</summary>
      <div class="sql-body">
        <button type="button" class="copy-sql-btn" data-copy-target="${sqlId}">${t("کپی")}</button>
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
            <span class="trace-tool">${t("مرحله")} ${faNumber(step.step)} ${escapeHtml(step.tool_name)}</span>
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
      <summary>${t("جزئیات پردازش (")}${faNumber(trace.length)} ${t("مرحله)")}</summary>
      <div class="trace-list">${items}</div>
    </details>
  `;
}

function applyChartTheme(config, theme) {
  const cherry = theme.getPropertyValue("--cherry").trim();
  const olive = theme.getPropertyValue("--olive").trim();
  const butter = theme.getPropertyValue("--butter").trim();
  const oat = theme.getPropertyValue("--oat").trim();
  // Additional shades retain distinguishable categories in multi-series charts.
  const colors = [
    [cherry, cherry], [olive, olive], [butter, "#8d681b"], [oat, "#88725b"],
    ["#b8796d", cherry], ["#8b9e5c", olive], ["#d2ad55", "#8d681b"], ["#303b16", "#303b16"],
  ];
  for (const [index, dataset] of (config.data?.datasets || []).entries()) {
    const color = colors[index % colors.length];
    if (config.type === "pie" || config.type === "doughnut") {
      dataset.backgroundColor = dataset.data.map((_, i) => colors[i % colors.length][0]);
      dataset.borderColor = dataset.data.map((_, i) => colors[i % colors.length][1]);
    } else {
      dataset.backgroundColor = config.type === "line" && dataset.fill ? `${color[0]}26` : color[0];
      dataset.borderColor = color[1];
    }
  }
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
          <span>${t("نمودار (")}${escapeHtml(data.chart.type || "chart")})</span>
          <button type="button" class="btn btn-ghost btn-sm" data-download-chart="${chartCanvasId}">${t("دریافت تصویر")}</button>
        </div>
        <div class="chart-canvas-wrap">
          <canvas id="${chartCanvasId}" role="img" aria-label="${escapeHtml(data.chart.options?.plugins?.title?.text || t("نمودار تحلیل"))}"></canvas>
        </div>
      </div>
    `;
  }

  const pills = [];
  let verification = "";
  const warnings = data.verification?.warnings || [];
  if (data.verification) {
    const isOk = data.verification.grounded;
    verification = `<span class="meta-pill ${isOk ? "verified" : "review"}">${isOk ? t("✓ تأیید شده") : t("⚠ نیازمند بررسی")}</span>`;
  }
  if (typeof data.latency_ms === "number") {
    pills.push(`<span class="meta-pill">${t("زمان پاسخ")} ${(data.latency_ms / 1000).toFixed(2)}s</span>`);
  }
  if (data.token_usage && data.token_usage.total_tokens !== null) {
    pills.push(
      `<span class="meta-pill">${t("توکن‌ها")} ${data.token_usage.total_tokens} (in: ${data.token_usage.prompt_tokens}, out: ${data.token_usage.candidates_tokens})</span>`
    );
  } else {
    pills.push(`<span class="meta-pill">${t("توکن‌ها نامشخص")}</span>`);
  }

  targetEl.innerHTML = `
    <div class="response-heading"><strong>${t("تحلیل")}</strong>${verification}<button type="button" class="btn btn-ghost btn-sm" data-copy-answer>${t("کپی پاسخ")}</button></div>
    ${warnings.length ? `<div class="verification-warnings"><strong>${t("هشدارهای اعتبارسنجی")}</strong><ul>${warnings.map(warning => `<li dir="auto">${escapeHtml(warning)}</li>`).join("")}</ul></div>` : ""}
    <div class="ai-answer" dir="auto">${renderSimpleMarkdown(localizedServiceMessage(data.answer))}</div>
    ${chartHtml}
    ${buildTableHtml(data.table)}
    ${buildSqlHtml(data.sql)}
    ${buildTraceHtml(data.trace)}
    <div class="meta-strip">${pills.join("")}</div>
  `;

  // Render Chart.js instance if chart config is present
  if (chartCanvasId && data.chart) {
    const canvas = document.getElementById(chartCanvasId);
    if (typeof window.Chart === "function" && canvas) {
      try {
        const chartOptions = data.chart.options || {};
        const theme = getComputedStyle(document.documentElement);
        applyChartTheme(data.chart, theme);
        if (isPersian && Array.isArray(data.chart.data?.labels)) {
          data.chart.data.labels = data.chart.data.labels.map(label => /^\d{4}[-/]\d{1,2}[-/]\d{1,2}$/.test(String(label)) ? persianDigits(label) : label);
        }
        data.chart.options = {
          ...chartOptions,
          locale: uiLocale,
          color: theme.getPropertyValue("--text").trim(),
          font: { ...chartOptions.font, family: getComputedStyle(document.body).fontFamily },
          plugins: {
            ...chartOptions.plugins,
            legend: { ...chartOptions.plugins?.legend, rtl: isPersian },
            tooltip: { ...chartOptions.plugins?.tooltip, rtl: isPersian },
          },
          ...(window.matchMedia("(prefers-reduced-motion: reduce)").matches ? { animation: false } : {}),
        };
        const chart = new window.Chart(canvas.getContext("2d"), data.chart);
        chartInstances.set(chartCanvasId, chart);
      } catch {
        canvas.parentElement.textContent = t("نمایش نمودار ناموفق بود. نتایج در جدول زیر موجود است.");
      }
    } else if (canvas) {
      canvas.parentElement.innerHTML =
        `<div class="empty-hint">${t("نمایش نمودار امکان‌پذیر نیست. داده‌ها در جدول زیر موجود است.")}</div>`;
    }
  }

  // Bind Copy SQL buttons
  const answerButton = targetEl.querySelector("[data-copy-answer]");
  answerButton.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(data.answer || "");
      answerButton.textContent = t("کپی شد");
    } catch {
      answerButton.textContent = t("کپی ناموفق");
    }
    setTimeout(() => { answerButton.textContent = t("کپی پاسخ"); }, 1500);
  });
  targetEl.querySelectorAll("[data-copy-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pre = document.getElementById(btn.getAttribute("data-copy-target"));
      if (!pre) return;
      try {
        await navigator.clipboard.writeText(pre.textContent);
        btn.textContent = t("کپی شد");
        setTimeout(() => (btn.textContent = t("کپی")), 1500);
      } catch {
        btn.textContent = t("ناموفق");
      }
    });
  });

  // Bind دریافت تصویر button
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

  if (!document.getElementById("page-analyst").hidden) {
    targetEl.scrollIntoView({ block: "start", inline: "nearest" });
  }
}

async function handleUpload(event, kind) {
  event.preventDefault();
  if (!workspaceId || uploadBusy) return;
  const input = document.getElementById(`${kind}-file`);
  const statusEl = document.getElementById(`${kind}-status`);
  if (!input.files.length) return;
  const file = input.files[0];
  const extension = file.name.split(".").pop().toLowerCase();
  const allowed = ["pdf", "md", "txt"];
  if (!allowed.includes(extension)) {
    statusEl.className = "status-msg err";
    statusEl.textContent = `${t("فرمت فایل پشتیبانی نمی‌شود. انتخاب کنید")} ${allowed.join(", ")}.`;
    return;
  }
  const maxSize = (sessionState?.max_upload_size_mb || 20) * 1024 * 1024;
  if (file.size === 0 || file.size > maxSize) {
    statusEl.className = "status-msg err";
    statusEl.textContent = `${t("فایل معتبر با حداکثر حجم")} ${maxSize / 1024 / 1024} ${t("مگابایت.")}`;
    return;
  }
  const generation = workspaceGeneration;
  const formData = new FormData();
  formData.append("file", file);
  formData.append("workspace_id", workspaceId);
  uploadBusy = true;
  updateControls();
  statusEl.className = "status-msg";
  statusEl.textContent = t("در حال بارگذاری و ثبت سند…");
  try {
    const res = await fetchJson(`${API_BASE}/kb/upload`, {
      method: "POST",
      body: formData,
    });
    if (generation !== workspaceGeneration) return;
    statusEl.className = "status-msg ok";
    statusEl.textContent = isPersian ? `سند «${res.filename}» ثبت شد (${faNumber(res.chunk_count)} بخش).` : `Document "${res.filename}" indexed (${faNumber(res.chunk_count)} chunks).`;
    input.value = "";
    updateFileName(kind);
    document.getElementById(`${kind}-search`).value = "";
    await loadKBDocuments();
  } catch (err) {
    if (generation === workspaceGeneration) {
      statusEl.className = "status-msg err";
      statusEl.textContent = `${t("خطا —")} ${err.message}`;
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
      body: JSON.stringify({ question, workspace_id: workspaceId, dashboard_context: document.getElementById("assistant-dashboard-scope").checked ? dashboardContext() : null }),
    });
    if (generation === workspaceGeneration) renderAIResponse(loadingEl, data);
  } catch (err) {
    if (generation === workspaceGeneration) loadingEl.innerHTML = `<div class="status-msg err"><strong>${t("درخواست ناموفق بود.")}</strong> ${escapeHtml(err.message)}</div>`;
  } finally {
    if (generation === workspaceGeneration) {
      chatBusy = false;
      updateControls();
      if (!document.getElementById("page-analyst").hidden) input.focus();
    }
  }
}

document.addEventListener("DOMContentLoaded", () => {
  for (const kind of ["dataset", "kb"]) {
    if (kind === "kb") setupUpload(kind);
    document.getElementById(`${kind}-search`).addEventListener("input", () => filterLibrary(kind));
  }
  window.addEventListener("hashchange", showPage);
  document.getElementById("menu-toggle").addEventListener("click", event => {
    const open = document.getElementById("main-nav").classList.toggle("is-open");
    event.currentTarget.setAttribute("aria-expanded", String(open));
  });
  document.querySelectorAll(".main-nav a, .brand").forEach(link => {
    link.addEventListener("click", event => {
      if (link.getAttribute("aria-disabled") === "true") { event.preventDefault(); return; }
      document.getElementById("main-nav").classList.remove("is-open");
      document.getElementById("menu-toggle").setAttribute("aria-expanded", "false");
    });
  });
  showPage();
  document.getElementById("refresh-btn").addEventListener("click", () => {
    if (!sessionState) initializeSession();
    else { checkHealth(); loadDatasets(); loadKBDocuments(); loadSources(); refreshDashboard(true); }
  });
  document.getElementById("workspace-select").addEventListener("change", event => {
    if (chatBusy || uploadBusy) return;
    clearWorkspace();
    workspaceId = event.target.value;
    updateWorkspaceLabel();
    updateControls();
    loadDatasets();
    loadKBDocuments();
    loadSources();
    refreshDashboard();
  });
  document.getElementById("login-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = document.getElementById("login-btn");
    const status = document.getElementById("login-status");
    const password = document.getElementById("login-password");
    button.disabled = true;
    status.textContent = t("در حال ورود…");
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
