/* Shared dashboard views, date filters, and read-only metric requests. */
const dashboardPages = ["overview", "sales", "finance", "customers", "products"];
const dashboardRoot = () => document.getElementById("dashboard-content");
const dashboardSettingsRoot = () => document.getElementById("dashboard-settings");
const dashCharts = new Map();
const dashFormatter = new Intl.NumberFormat(uiLocale, { maximumFractionDigits: 2 });
const calendarFormatter = new Intl.DateTimeFormat("en-US-u-ca-persian", { timeZone: "Asia/Tehran", year: "numeric", month: "numeric", day: "numeric" });
const dashDateTime = new Intl.DateTimeFormat(isPersian ? "fa-IR-u-ca-persian" : "en-US", { timeZone: "Asia/Tehran", dateStyle: "medium", timeStyle: "short" });
const monthNames = [t("فروردین"), t("اردیبهشت"), t("خرداد"), t("تیر"), t("مرداد"), t("شهریور"), t("مهر"), t("آبان"), t("آذر"), t("دی"), t("بهمن"), t("اسفند")];
const DASH_COLORS = { primary: "#18785f", compare: "#687b70", ink: "#243c34", grid: "#e6ece8", negative: "#a63e51", neutral: "#6a7771", light: "#d5e9e0", gold: "#ad8545" };
const stateLabels = { manual: t("ورود دستی"), scheduled: t("همگام‌سازی دوره‌ای"), syncing: t("در حال همگام‌سازی"), stale: t("نیاز به به‌روزرسانی"), failed: t("خطای همگام‌سازی"), disconnected: t("قطع اتصال"), quality: t("نیازمند بررسی کیفیت") };
const grainLabels = { day: t("روزانه"), week: t("هفتگی"), "30_days": t("بازه‌های ۳۰ روزه") };
let dashReport = null;
let dashPage = "overview";
let dashVisiblePage = "overview";
let dashQuery = {};
let dashSelected = null;
let dashDimension = null;
let dashComparison = true;
let dashChartType = "line";
let dashSort = "desc";
let dashSearch = "";
let dashSearchTimer = null;
let dashSearchResult = null;
let dashSearchController = null;
let dashController = null;
let dashStatusController = null;
let dashTimer = null;
let dashError = "";
let dashCatalogSignature = null;
let dashCalendar = null;
let dashRangeOpen = false;
let dashDraft = {};
let dashSettingsDirty = false;

function dashboardContext() {
  if (!dashReport?.dataset) return null;
  const { period, filter } = dashReport;
  return { start: period.start, end: period.requested_end, calendar: "gregorian", dimension: filter?.dimension || null, value: filter?.value || null, metric_id: dashSelected };
}
function updateAssistantScope() {
  const summary = document.getElementById("assistant-scope-summary");
  if (!dashReport?.dataset || !document.getElementById("assistant-dashboard-scope").checked) { summary.textContent = ""; return; }
  const period = dashReport.period;
  const parts = [];
  if (period.start) parts.push(`${dashDate(isPersian ? period.start_jalali : period.start)} ${t("تا")} ${dashDate(isPersian ? period.end_jalali : period.end)}`);
  if (dashReport.filter) parts.push(`${t("فیلتر فعال:")} ${dashReport.filter.label}`);
  if (dashSelected && getMetric(dashSelected)) parts.push(getMetric(dashSelected).label);
  summary.textContent = parts.join(" · ");
}
function getMetric(id) { return dashReport?.metrics.find(metric => metric.id === id); }
function unitLabel(unit) { return unit === "rial" ? (dashReport?.config.display_currency === "rial" ? t("ریال") : t("تومان")) : unit === "percent" ? t("درصد") : unit === "quantity" ? t("عدد") : unit === "unspecified" ? t("واحد ثبت‌شده") : ""; }
function scaledNumber(value, unit) {
  if (value === null || value === undefined) return null;
  const number = Number(value);
  if (!Number.isFinite(number)) return null;
  return unit === "rial" && dashReport?.config.display_currency === "toman" ? number / 10 : number;
}
function formatValue(value, unit) {
  if (value === null || value === undefined) return "—";
  // Keep very large integral amounts exact when the gateway returns a string.
  if (typeof value === "string" && /^-?\d+$/.test(value)) {
    const number = BigInt(value);
    if (unit === "rial" && dashReport?.config.display_currency === "toman") {
      const whole = number / 10n, remainder = number < 0n ? -(number % 10n) : number % 10n;
      return (number < 0n && whole === 0n ? "−" : "") + dashFormatter.format(whole) + (remainder ? `${isPersian ? "٫" : "."}${dashFormatter.format(remainder)}` : "");
    }
    return dashFormatter.format(number);
  }
  const numeric = scaledNumber(value, unit);
  return Number.isFinite(numeric) ? dashFormatter.format(numeric) : "—";
}
function persianDigits(value) { return isPersian ? String(value ?? "").replace(/\d/g, digit => "۰۱۲۳۴۵۶۷۸۹"[Number(digit)]) : String(value ?? ""); }
function latinDigits(value) { return String(value ?? "").replace(/[۰-۹]/g, digit => "۰۱۲۳۴۵۶۷۸۹".indexOf(digit)).replace(/[٠-٩]/g, digit => "٠١٢٣٤٥٦٧٨٩".indexOf(digit)); }
function dashDate(value) { return value ? persianDigits(value) : "—"; }
function timestamp(value) { return value ? dashDateTime.format(new Date(value)) : "—"; }
function dateInputValue(value) { return value ? persianDigits(value) : ""; }
function addDays(value, days) { const result = new Date(value); result.setUTCDate(result.getUTCDate() + days); return result; }
function jalaliParts(value) { return Object.fromEntries(calendarFormatter.formatToParts(value).filter(part => ["year", "month", "day"].includes(part.type)).map(part => [part.type, Number(part.value)])); }
function jalaliToDate(year, month, day) {
  let cursor = new Date(Date.UTC(year + 621, 2, 18, 12));
  for (let index = 0; index < 375; index++, cursor = addDays(cursor, 1)) {
    const p = jalaliParts(cursor);
    if (p.year === year && p.month === month && p.day === day) return cursor;
  }
  return null;
}

function destroyDashCharts() {
  for (const chart of dashCharts.values()) chart.destroy();
  dashCharts.clear();
}
function clearRankSearch() {
  clearTimeout(dashSearchTimer);
  dashSearchController?.abort(); dashSearchController = null;
  dashSearchResult = null;
}
function resetDashboard() {
  clearRankSearch();
  dashController?.abort(); dashController = null;
  dashStatusController?.abort(); dashStatusController = null;
  clearTimeout(dashTimer);
  destroyDashCharts();
  dashReport = null; dashQuery = {}; dashSelected = null; dashDimension = null; dashError = ""; dashCatalogSignature = null; dashCalendar = null; dashSettingsDirty = false;
  dashSort = "desc"; dashSearch = ""; dashComparison = true; dashRangeOpen = false; dashDraft = {};
  dashboardRoot().innerHTML = `<div class="dashboard-loading" role="status">${t("در حال دریافت شاخص‌ها…")}</div>`;
  dashboardSettingsRoot().innerHTML = `<p class="empty-hint">${t("در حال دریافت تنظیمات…")}</p>`;
  updateAssistantScope();
  document.querySelectorAll("[data-analytical-nav]").forEach(link => link.setAttribute("aria-disabled", "true"));
}

function dashboardPageChanged(page) {
  dashVisiblePage = page;
  if (dashboardPages.includes(page)) {
    if (dashPage !== page) { dashPage = page; dashSelected = null; dashDimension = null; dashSearch = ""; dashSort = "desc"; clearRankSearch(); }
    if (dashReport) renderDashboard();
    else if (workspaceId) refreshDashboard();
  } else {
    destroyDashCharts();
    if (page === "analyst") updateAssistantScope();
    if (page === "settings" && dashReport && !dashSettingsDirty) renderDashboardSettings();
  }
}

function dashboardDataChanged(datasets) {
  const signature = JSON.stringify(datasets.map(item => [item.id, item.row_count, item.table_name]));
  const changed = dashCatalogSignature !== null && signature !== dashCatalogSignature;
  dashCatalogSignature = signature;
  if (changed && workspaceId) refreshDashboard(true);
}

function scheduleDashboardPoll() {
  clearTimeout(dashTimer);
  if (!workspaceId || document.hidden) return;
  dashTimer = setTimeout(pollDashboard, (dashReport?.config.poll_seconds || 30) * 1000);
}

async function pollDashboard() {
  if (!workspaceId || document.hidden || dashController || dashStatusController) { scheduleDashboardPoll(); return; }
  const generation = workspaceGeneration;
  const controller = new AbortController();
  dashStatusController = controller;
  try {
    const status = await fetchJson(`${API_BASE}/metrics/status?${workspaceQuery()}`, { signal: controller.signal });
    if (generation !== workspaceGeneration || controller.signal.aborted) return;
    const fingerprint = value => JSON.stringify([value?.semantic_revision, value?.sources.map(source => [source.id, source.revision, source.state, source.stale, source.last_success_at, source.next_sync_at])]);
    if (!dashReport || fingerprint(status) !== fingerprint(dashReport.status) || dashError) await refreshDashboard();
  } catch (error) {
    if (generation === workspaceGeneration && !controller.signal.aborted && dashReport) {
      dashError = t("دریافت وضعیت به‌روزرسانی ناموفق بود.");
      if (dashboardPages.includes(dashVisiblePage)) renderDashboard();
    }
  } finally {
    if (dashStatusController === controller) dashStatusController = null;
    scheduleDashboardPoll();
  }
}

async function refreshDashboard(force = false) {
  if (!workspaceId) return;
  if (dashController && !force) return;
  if (force) { dashController?.abort(); dashStatusController?.abort(); }
  const controller = new AbortController();
  dashController = controller;
  const generation = workspaceGeneration;
  const query = new URLSearchParams({ workspace_id: workspaceId, ...dashQuery });
  const firstLoad = !dashReport;
  dashError = "";
  if (dashboardPages.includes(dashVisiblePage) && firstLoad) dashboardRoot().innerHTML = `<div class="dashboard-loading" role="status"><span class="spinner"></span> ${t("در حال محاسبه شاخص‌ها…")}</div>`;
  try {
    const data = await fetchJson(`${API_BASE}/metrics/dashboard?${query}`, { signal: controller.signal });
    if (generation !== workspaceGeneration || controller.signal.aborted || dashController !== controller) return;
    clearRankSearch();
    dashReport = data;
    if (!isPersian) for (const metric of data.metrics) {
      metric.label = metric.label_en || t(metric.label);
      metric.description = metric.description_en || t(metric.description);
      metric.reason = metric.reason_en || t(metric.reason);
    }
    for (const group of Object.values(data.breakdowns)) group.label = t(group.label);
    data.warnings = data.warnings.map(t);
    for (const insight of data.insights) if (insight.kind === "increase" || insight.kind === "decrease" || insight.kind === "historical_change") insight.label = t(insight.label);
    if (force) dashDraft = {};
    document.querySelectorAll("[data-analytical-nav]").forEach(link => {
      const enabled = Boolean(data.dataset || data.pages[link.dataset.pageLink]?.length);
      link.setAttribute("aria-disabled", String(!enabled));
      link.title = data.pages[link.dataset.pageLink]?.length ? "" : t("اطلاعات کافی برای این بخش وجود ندارد");
    });
    if (!dashSettingsDirty) renderDashboardSettings();
    if (dashboardPages.includes(dashVisiblePage)) renderDashboard();
    else if (dashVisiblePage === "analyst") updateAssistantScope();
  } catch (error) {
    if (generation !== workspaceGeneration || controller.signal.aborted || dashController !== controller) return;
    dashError = error.message;
    dashDraft = {};
    // Restore the last accepted query after an invalid filter. Its data is
    // still visible, and the error makes the failed refresh explicit.
    if (dashReport) {
      dashQuery = dashReport.period.preset ? { preset: dashReport.period.preset } : dashReport.period.start ? { start: dashReport.period.start, end: dashReport.period.requested_end, calendar: "gregorian" } : {};
      if (dashReport.filter) Object.assign(dashQuery, { dimension: dashReport.filter.dimension, value: dashReport.filter.value });
    }
    if (dashboardPages.includes(dashVisiblePage)) renderDashboard();
  } finally {
    if (dashController === controller) { dashController = null; scheduleDashboardPoll(); }
  }
}

function comparisonText(metric) {
  if (!dashComparison) return "";
  if (metric.change === null) return `<span class="kpi-no-change">${t("مقایسه در دسترس نیست")}</span>`;
  const up = Number(metric.change) > 0, down = Number(metric.change) < 0;
  const positive = metric.id === "total_cost" ? down : up;
  const tone = !up && !down ? "neutral" : positive ? "positive" : "negative";
  const sign = up ? "+" : down ? "−" : "";
  const deltaUnit = metric.unit === "percent" ? t("واحد درصد") : unitLabel(metric.unit);
  const absolute = typeof metric.change === "string" ? metric.change.replace(/^-/,"") : Math.abs(metric.change);
  const change = metric.change_percent === null ? `${sign}${formatValue(absolute, metric.unit)} ${deltaUnit}` : `${sign}${formatValue(Math.abs(Number(metric.change_percent)), "percent")}${isPersian ? "٪" : "%"}`;
  return `<span class="kpi-delta ${tone}"><span aria-hidden="true">${up ? "↗" : down ? "↘" : "—"}</span> <bdi>${change}</bdi></span><span class="kpi-absolute">${metric.change_percent === null ? t("تغییر مطلق") : `<bdi>${sign}${formatValue(absolute, metric.unit)}</bdi> ${deltaUnit}`}</span>`;
}

function metricCard(metric) {
  const selected = metric.id === dashSelected;
  return `<button class="kpi-card ${selected ? "is-selected" : ""}" type="button" data-dash-metric="${metric.id}" aria-pressed="${selected}" title="${escapeHtml(metric.description)}"><span class="kpi-title">${escapeHtml(metric.label)}<span class="kpi-info" aria-hidden="true">ⓘ</span></span><span class="kpi-value" data-kpi-value="${metric.id}"><bdi>${formatValue(metric.value, metric.unit)}</bdi><small>${unitLabel(metric.unit)}</small></span><span class="kpi-foot">${comparisonText(metric)}</span><span class="sparkline-wrap"><canvas id="spark-${metric.id}" aria-hidden="true"></canvas></span></button>`;
}

function renderDateFilters(report) {
  const p = report.period;
  const startDate = isPersian ? p.start_jalali : p.start;
  const endDate = isPersian ? p.requested_end_jalali : p.requested_end;
  return `<div class="dash-filter-panel ${dashRangeOpen ? "range-open" : ""}"><div class="dash-filter-main"><div class="dash-date-preset"><label for="dash-preset">${t("بازه زمانی")}</label><select id="dash-preset" ${p.start ? "" : "disabled"}>${optionList([["",t("بازه انتخابی")],["7",t("۷ روز اخیر داده‌ها")],["30",t("۳۰ روز اخیر داده‌ها")],["90",t("۹۰ روز اخیر داده‌ها")],["month",t("ماه شمسی جاری")],["all",t("تمام داده‌ها")]], p.preset || "")}</select></div><button type="button" class="dash-custom-toggle btn btn-ghost btn-sm" data-toggle-range aria-expanded="${dashRangeOpen}" ${p.start ? "" : "disabled"}>${t("بازه دلخواه")} ▾</button><div class="dash-date-field"><label for="dash-start">${isPersian ? t("از تاریخ شمسی") : "Start date"}</label><div class="date-input-wrap"><input id="dash-start" type="${isPersian ? "text" : "date"}" inputmode="numeric" dir="ltr" value="${escapeHtml(dashDraft["dash-start"] ?? dateInputValue(startDate))}" placeholder="${isPersian ? "۱۴۰۵/۰۱/۰۱" : "YYYY-MM-DD"}" ${p.start ? "" : "disabled"}><button type="button" class="calendar-button" ${isPersian ? "" : "hidden"} data-calendar-for="dash-start" aria-label="${t("تقویم تاریخ شروع")}" ${p.start ? "" : "disabled"}>▦</button></div></div><div class="dash-date-field"><label for="dash-end">${isPersian ? t("تا تاریخ شمسی") : "End date"}</label><div class="date-input-wrap"><input id="dash-end" type="${isPersian ? "text" : "date"}" inputmode="numeric" dir="ltr" value="${escapeHtml(dashDraft["dash-end"] ?? dateInputValue(endDate))}" placeholder="${isPersian ? "۱۴۰۵/۰۱/۳۰" : "YYYY-MM-DD"}" ${p.start ? "" : "disabled"}><button type="button" class="calendar-button" ${isPersian ? "" : "hidden"} data-calendar-for="dash-end" aria-label="${t("تقویم تاریخ پایان")}" ${p.start ? "" : "disabled"}>▦</button></div></div><button class="btn btn-primary btn-sm dash-apply-range" id="dash-apply-range" ${p.start ? "" : "disabled"}>${t("اعمال بازه")}</button><label class="dash-compare"><input id="dash-compare" type="checkbox" ${dashComparison ? "checked" : ""} ${p.start ? "" : "disabled"}> ${t("مقایسه با دوره قبل")}</label></div><div class="dash-calendar" id="dash-calendar" hidden></div><div class="dash-filter-caption">${p.start ? `<span>${t("دوره جاری")} ${dashDate(startDate)} ${t("تا")} ${dashDate(isPersian ? p.end_jalali : p.end)}</span>${dashComparison ? `<span>${t("دوره قبل")} ${dashDate(isPersian ? p.previous_start_jalali : p.previous_start)} ${t("تا")} ${dashDate(isPersian ? p.previous_end_jalali : p.previous_end)}${p.comparison_available ? "" : t(" (داده کافی نیست)")}</span>` : ""}${p.incomplete ? `<span class="dash-warning-text">◷ ${t("دوره ناقص، مقایسه هم‌مدت")}</span>` : ""}${p.coverage_incomplete ? `<span class="dash-warning-text">${t("پوشش کامل بازه در داده موجود نیست.")}</span>` : ""}` : `<span>${t("نمایش کل داده‌ها، تاریخ معتبر برای فیلتر در دسترس نیست.")}</span>`}${report.filter ? `<button class="dash-filter-chip" data-clear-filter>${t("فیلتر فعال:")} ${escapeHtml(report.filter.label)} ×</button>` : ""}</div></div>`;
}

function renderInsight(item) {
  if (item.kind === "product_no_activity") return `<div class="insight-row warning"><span class="insight-symbol">!</span><p><strong dir="auto">${escapeHtml(item.label)}</strong><span>${t("اطلاعاتی در بازه جاری مشاهده نشده است.")}</span></p></div>`;
  if (["failed", "stale", "quality"].includes(item.kind)) return `<div class="insight-row warning"><span class="insight-symbol">!</span><p><strong dir="auto">${escapeHtml(item.label)}</strong><span>${item.kind === "failed" ? t("آخرین همگام‌سازی با خطا روبه‌رو شده است.") : item.kind === "quality" ? t("بعضی سطرها نیازمند بررسی کیفیت هستند.") : t("از زمان به‌روزرسانی برنامه‌ریزی‌شده گذشته است.")}</span></p></div>`;
  const negative = item.percent < 0;
  return `<div class="insight-row ${negative ? "negative" : "positive"}"><span class="insight-symbol">${negative ? "↘" : "↗"}</span><p><strong dir="auto">${escapeHtml(item.label)}</strong><span>${dashFormatter.format(Math.abs(item.percent))}${isPersian ? "٪" : "%"} ${negative ? t("کاهش") : t("افزایش")} ${item.kind === "historical_change" ? t("نسبت به میانه ۳ بازه گذشته") : t("نسبت به دوره قبل")}</span></p></div>`;
}

function insightsPanel(report) {
  const visibleInsights = dashComparison ? report.insights : report.insights.filter(item => ["failed", "stale", "quality"].includes(item.kind));
  return `<aside class="dash-panel insight-panel"><div class="panel-heading"><div><h2>${t("نکات مهم کسب‌وکار")}</h2><p>${t("بر اساس تغییرات مشاهده‌شده")}</p></div><span class="panel-symbol" aria-hidden="true">◇</span></div><div class="insight-list">${visibleInsights.length ? visibleInsights.map(renderInsight).join("") : `<div class="insight-empty"><span aria-hidden="true">✓</span><p>${t("در این بازه تغییر معناداری با داده کافی تشخیص داده نشد.")}</p></div>`}</div>${report.warnings.length ? `<details class="dash-warnings"><summary>${t("بررسی کیفیت داده (")}${dashFormatter.format(report.warnings.length)})</summary><ul>${report.warnings.map(warning => `<li>${escapeHtml(warning)}</li>`).join("")}</ul></details>` : ""}</aside>`;
}

function statusPanel(report) {
  return `<section class="dash-panel dash-status-panel"><div class="panel-heading"><div><h2>${t("وضعیت منابع داده")}</h2><p>${t("آخرین ورود موفق هر منبع")}</p></div><a class="dash-text-link" href="#datasets">${t("مدیریت منابع ‹")}</a></div>${report.status.sources.length ? `<div class="status-list">${report.status.sources.map(source => `<div class="dash-source-row"><span class="source-dot ${source.state}"></span><div class="dash-source-name"><strong dir="auto">${escapeHtml(source.name)}</strong><span>${source.kind === "sheets" ? "Google Sheets" : source.kind === "excel" ? "Excel" : "CSV"}</span></div><span class="source-status-label ${source.state}">${stateLabels[source.state] || t("نامشخص")}</span><span class="dash-source-time">${timestamp(source.last_success_at)}</span>${source.last_error ? `<small class="dash-status-error">${escapeHtml(t(source.last_error))}</small>` : ""}</div>`).join("")}</div>` : `<p class="empty-hint">${t("منبع داده‌ای ثبت نشده است.")}</p>`}</section>`;
}

function availableDimensions(report) {
  const keys = Object.keys(report.breakdowns);
  if (dashPage === "customers") return keys.includes("customer") ? ["customer", ...keys.filter(key => key !== "customer")] : keys;
  if (dashPage === "finance") return keys.filter(key => key !== "customer");
  return ["product", "category", "branch", "customer"].filter(key => keys.includes(key));
}
function breakdownPanel(report) {
  const dimensions = availableDimensions(report);
  if (!dimensions.length) return "";
  if (!dimensions.includes(dashDimension)) dashDimension = dimensions[0];
  const group = report.breakdowns[dashDimension];
  const metric = getMetric(group.metric);
  const rankOptions = report.metrics.filter(item => item.available && group.rows.some(row => row.values[item.id] != null || row.previous[item.id] != null)).map(item => [item.id, item.label]);
  return `<section class="dash-panel breakdown-panel"><div class="panel-heading"><div><h2>${t("عملکرد به تفکیک")} ${escapeHtml(group.label)}</h2><p>${escapeHtml(metric?.label || t("عملکرد"))} ${t("در دوره جاری")}</p></div><div class="dash-tabs">${dimensions.map(key => `<button type="button" data-dash-dimension="${key}" aria-pressed="${dashDimension === key}">${escapeHtml(report.breakdowns[key].label)}</button>`).join("")}</div></div><div class="breakdown-layout"><div class="rank-chart-side"><div class="rank-chart-heading"><h3>${dashSort === "asc" ? t("کمترین عملکرد") : t("بیشترین عملکرد")}</h3><button type="button" class="dash-text-link" data-dash-sort="${dashSort === "asc" ? "desc" : "asc"}">${dashSort === "asc" ? t("نمایش بیشترین") : t("نمایش کمترین")}</button></div><div class="rank-canvas"><canvas id="rank-chart" role="img" aria-label="${t("نمودار رتبه‌بندی")} ${escapeHtml(group.label)}"></canvas></div></div><div class="rank-table-side"><div class="rank-table-toolbar"><label class="rank-metric-label">${t("شاخص")}<select id="dash-rank-metric" aria-label="${t("شاخص")}">${optionList(rankOptions, group.metric)}</select></label><label class="visually-hidden" for="dash-search">${t("جستجو")}</label><input class="search-input" id="dash-search" placeholder="${t("جستجوی")} ${escapeHtml(group.label)}…" value="${escapeHtml(dashSearch)}"><span>${dashFormatter.format(group.total_groups)} ${t("مورد")}</span><small id="rank-search-status" role="status"></small></div><div class="rank-table-scroll"><table class="dash-table"><thead><tr><th>${escapeHtml(group.label)}</th><th><button type="button" data-dash-sort="${dashSort === "asc" ? "desc" : "asc"}">${escapeHtml(metric?.label || t("مقدار"))} ${dashSort === "asc" ? "↑" : "↓"}</button></th><th>${t("تعداد سفارش")}</th>${dashComparison && report.period.comparison_available ? `<th>${t("دوره قبل")}</th>` : ""}</tr></thead><tbody id="dash-rank-rows"></tbody></table></div>${group.total_groups > group.rows.length ? `<p class="field-hint">${t("نمایش گروه‌های بالا و پایین رتبه‌بندی")}</p>` : ""}</div></div></section>`;
}

function extraPanel(report) {
  const metric = getMetric("new_customers"), returning = getMetric("returning_customers");
  if (dashPage === "customers" && metric?.value !== null && metric?.value !== undefined && returning?.value !== null && returning?.value !== undefined && Number(metric.value) + Number(returning.value) > 0) {
    return `<section class="dash-panel extra-panel"><div class="panel-heading"><div><h2>${t("ترکیب مشتریان")}</h2><p>${t("بر اساس اولین خرید مشاهده‌شده در داده‌های موجود")}</p></div></div><div class="customer-totals"><span>${escapeHtml(metric.label)}: <strong>${formatValue(metric.value, metric.unit)}</strong></span><span>${escapeHtml(returning.label)}: <strong>${formatValue(returning.value, returning.unit)}</strong></span></div><div class="extra-chart-wrap"><canvas id="customer-donut" role="img" aria-label="${t("نسبت مشتریان جدید و بازگشتی")}"></canvas></div></section>`;
  }
  if (dashPage === "finance" && getMetric("total_cost")?.available && (getMetric("net_revenue")?.available || getMetric("total_sales")?.available) && report.series.points.length && getMetric("total_cost")?.unit === (getMetric("total_sales")?.available ? getMetric("total_sales").unit : getMetric("net_revenue").unit)) {
    return `<section class="dash-panel extra-panel"><div class="panel-heading"><div><h2>${t("درآمد و هزینه")}</h2><p>${t("مقایسه روند مبالغ در واحد یکسان")}</p></div></div><div class="extra-chart-wrap"><canvas id="finance-chart" role="img" aria-label="${t("نمودار مقایسه درآمد و هزینه")}"></canvas></div></section>`;
  }
  return "";
}

const PAGE_METRIC_IDS = {sales: ["total_sales", "net_revenue", "order_count", "average_order_value", "products_sold"], finance: ["net_revenue", "total_sales", "total_cost", "gross_profit", "gross_margin", "net_profit"], customers: ["unique_customers", "new_customers", "returning_customers", "purchase_frequency"], products: ["products_sold", "total_sales", "net_revenue", "order_count"]};
function missingMetricsPanel(metrics) {
  if (!metrics.length) return "";
  return `<details class="dash-panel missing-metrics"><summary>${t("شاخص‌های نیازمند اطلاعات بیشتر")} (${dashFormatter.format(metrics.length)})</summary><p>${t("برای فعال شدن این شاخص‌ها، داده یا تعریف لازم را در تنظیمات تکمیل کنید.")}</p><ul>${metrics.map(metric => `<li><strong>${escapeHtml(metric.label)}</strong> — ${escapeHtml(metric.reason || "")}</li>`).join("")}</ul><a href="#settings" class="btn btn-ghost">${t("تعریف شاخص‌ها")}</a></details>`;
}
function seriesTable(report, metric) {
  if (!metric || !report.series.points.length) return "";
  const comparison = dashComparison && report.period.comparison_available;
  return `<details class="series-data"><summary>${t("نمایش داده‌ها")}</summary><div class="table-wrap"><table class="dash-table"><thead><tr><th>${t("تاریخ")}</th><th>${t("دوره جاری")} (${unitLabel(metric.unit)})</th>${comparison ? `<th>${t("دوره قبل")}</th>` : ""}</tr></thead><tbody>${report.series.points.map(point => `<tr><td>${dashDate(isPersian ? point.label : point.date)}</td><td>${formatValue(point.values[metric.id], metric.unit)}</td>${comparison ? `<td>${formatValue(point.previous[metric.id], metric.unit)}</td>` : ""}</tr>`).join("")}</tbody></table></div></details>`;
}
function renderDashboard() {
  destroyDashCharts(); dashCalendar = null;
  const report = dashReport;
  if (!report) {
    dashboardRoot().innerHTML = `<div class="dashboard-empty"><div class="empty-dashboard-mark" aria-hidden="true">▥</div><h1>${dashError ? t("دریافت داشبورد ناموفق بود") : t("نمای کلی کسب‌وکار")}</h1><p>${escapeHtml(dashError || t("در حال دریافت داده‌های شما هستیم."))}</p><button type="button" class="btn btn-primary" data-dash-retry>${t("تلاش مجدد")}</button></div>`;
    return;
  }
  const currentIds = report.pages[dashPage] || [];
  const cards = currentIds.map(getMetric).filter(Boolean).slice(0, 6);
  if (!cards.some(metric => metric.id === dashSelected)) dashSelected = cards[0]?.id || null;
  const selected = getMetric(dashSelected);
  const empty = !cards.length;
  const missing = report.dataset ? report.metrics.filter(metric => !metric.available && (dashPage === "overview" || PAGE_METRIC_IDS[dashPage]?.includes(metric.id))) : [];
  const primarySource = report.status.sources.find(source => source.dataset_id === report.dataset?.id);
  const dataStatus = primarySource?.state === "disconnected" ? t("اتصال قطع شده") : report.status.attention_count ? t("نیاز به بررسی داده") : report.status.sources.some(source => source.state === "syncing") ? t("در حال همگام‌سازی") : report.status.sources.some(source => source.state === "scheduled") ? t("به‌روزرسانی دوره‌ای") : report.status.sources.length ? t("اطلاعات ثبت‌شده") : t("بدون منبع");
  dashboardRoot().innerHTML = `<header class="dash-hero"><div><div class="dash-eyebrow">${escapeHtml(report.workspace_name === "Default Workspace" ? t("کسب‌وکار من") : report.workspace_name)}</div><h1>${escapeHtml(pages[dashPage])}</h1><p>${report.dataset ? `${t("گزارش عملکرد از")} <strong dir="auto">${escapeHtml(report.dataset.name)}</strong>` : t("برای مشاهده عملکرد، منبع داده کسب‌وکار را مشخص کنید.")}</p></div><div class="dash-freshness"><span class="dash-fresh-dot ${report.status.attention_count || primarySource?.state === "disconnected" ? "attention" : ""}"></span><div><strong>${dataStatus}</strong><small>${t("آخرین ورود موفق")} ${timestamp(primarySource?.last_success_at || report.status.last_success_at)}</small>${report.period.coverage_end ? `<small>${t("آخرین تاریخ تراکنش")} ${dashDate(isPersian ? report.period.coverage_end_jalali : report.period.coverage_end)}</small>` : ""}</div><button class="btn btn-ghost btn-sm" type="button" data-dash-retry aria-label="${t("به‌روزرسانی داشبورد")}">↻</button></div></header>${dashError ? `<div class="dash-banner" role="alert">${escapeHtml(dashError)} ${t("آخرین داده معتبر نمایش داده می‌شود.")} <button type="button" data-dash-retry>${t("تلاش مجدد")}</button></div>` : ""}${renderDateFilters(report)}${empty ? `<div class="dashboard-empty"><div class="empty-dashboard-mark" aria-hidden="true">▥</div><h2>${report.dataset ? t("داده کافی برای این بخش وجود ندارد") : t("داشبورد شما آماده دریافت داده است")}</h2><p>${report.warnings.length ? escapeHtml(report.warnings[0]) : t("با افزودن فایل فروش یا اتصال منبع، شاخص‌های موجود نمایش داده می‌شوند.")}</p><div class="dash-empty-actions"><a class="btn btn-primary" href="#datasets">${report.dataset ? t("منابع داده") : t("افزودن منبع داده")}</a><a class="btn btn-ghost" href="#settings">${t("تعریف شاخص‌ها")}</a></div></div>` : `<section class="kpi-grid" data-count="${cards.length}" aria-label="${t("شاخص‌های کلیدی")}">${cards.map(metricCard).join("")}</section><div class="dash-main-grid"><section class="dash-panel performance-panel"><div class="panel-heading"><div><h2>${escapeHtml(selected?.label || t("روند عملکرد"))}</h2><p>${selected ? `${escapeHtml(unitLabel(selected.unit))}${report.series.grain ? ` · ${grainLabels[report.series.grain]}` : ""}` : ""}</p></div><div class="dash-tabs chart-type-tabs"><button type="button" data-chart-type="line" aria-pressed="${dashChartType === "line"}">${t("خطی")}</button><button type="button" data-chart-type="bar" aria-pressed="${dashChartType === "bar"}">${t("میله‌ای")}</button></div></div><div class="performance-chart-wrap">${report.series.points.length ? `<canvas id="performance-chart" role="img" aria-label="${t("نمودار روند شاخص انتخابی")}"></canvas>` : `<div class="chart-empty">${t("برای نمایش روند، ستون تاریخ معتبر لازم است.")}</div>`}</div><p class="chart-note">${escapeHtml(selected?.description || "")}${selected && report.series.points.some(point => point.values[selected.id] === null) ? t(" · بازه‌های بدون مشاهده خالی نمایش داده می‌شوند.") : ""}${report.period.incomplete ? t(" · داده تا آخرین تاریخ مشاهده‌شده") : ""}</p>${seriesTable(report, selected)}</section>${insightsPanel(report)}</div>${extraPanel(report)}${breakdownPanel(report)}`}${missingMetricsPanel(missing)}${statusPanel(report)}`;
  renderDashboardCharts();
}

function chartOptions(unit, extra = {}) {
  return { responsive: true, maintainAspectRatio: false, animation: false, locale: uiLocale, color: DASH_COLORS.ink, font: { family: "Vazirmatn, Tahoma, sans-serif" }, interaction: { mode: "index", intersect: false },
    plugins: { legend: { rtl: isPersian, labels: { usePointStyle: true, boxWidth: 8, padding: 16, font: { family: "Vazirmatn", size: 12 } } }, tooltip: { rtl: isPersian, titleFont: { family: "Vazirmatn" }, bodyFont: { family: "Vazirmatn" }, callbacks: { label: context => `${context.dataset.label || ""} ${context.raw === null ? t("بدون داده") : dashFormatter.format(context.parsed.y ?? context.parsed.x ?? context.raw)} ${unitLabel(unit)}` } } },
    scales: { x: { grid: { display: false }, ticks: { maxTicksLimit: 8, maxRotation: 0, font: { family: "Vazirmatn" } } }, y: { beginAtZero: true, grid: { color: DASH_COLORS.grid }, ticks: { callback: value => dashFormatter.format(value), maxTicksLimit: 6, font: { family: "Vazirmatn" } } } }, ...extra };
}

function makeChart(id, config) {
  const canvas = document.getElementById(id);
  if (!canvas || typeof Chart !== "function") return;
  try { const chart = new Chart(canvas, config); dashCharts.set(id, chart); }
  catch { const parent = canvas.parentElement; canvas.remove(); parent.textContent = t("نمایش نمودار ممکن نیست."); }
}

async function searchAllRanks() {
  const term = dashSearch.trim();
  const dimension = dashDimension;
  const acceptedReport = dashReport;
  const controller = new AbortController();
  dashSearchController = controller;
  try {
    const result = await fetchJson(`${API_BASE}/metrics/rank-search?${workspaceQuery()}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...dashQuery, rank_dimension: dimension, search: term.slice(0, 100) }), signal: controller.signal
    });
    if (controller.signal.aborted || acceptedReport !== dashReport || dimension !== dashDimension || term !== dashSearch.trim()) return;
    dashSearchResult = result.breakdowns[dimension]?.rows || [];
    destroyDashCharts(); renderDashboardCharts();
    const status = document.getElementById("rank-search-status");
    if (status) status.textContent = `${dashFormatter.format(dashSearchResult.length)} ${t("نتیجه")}`;
  } catch (error) {
    if (!controller.signal.aborted) { const status = document.getElementById("rank-search-status"); if (status) status.textContent = error.message; }
  } finally { if (dashSearchController === controller) dashSearchController = null; }
}
function sortedRankRows() {
  const group = dashReport?.breakdowns[dashDimension];
  if (!group) return [];
  const normalize = value => latinDigits(value.normalize("NFKC")).replaceAll("ي", "ی").replaceAll("ك", "ک").replace(/[\u200c\u200d]/g, " ").replace(/[\u0640\u064b-\u065f]/g, "").toLowerCase();
  const search = normalize(dashSearch.trim());
  const filtered = (dashSearchResult || group.rows).filter(item => !search || normalize(`${item.label} ${item.identifier}`).includes(search));
  return filtered.sort((a, b) => {
    const av = a.values[group.metric], bv = b.values[group.metric];
    if (av === null) return bv === null ? 0 : 1;
    if (bv === null) return -1;
    const compare = /^-?\d+$/.test(String(av)) && /^-?\d+$/.test(String(bv)) ? (BigInt(av) > BigInt(bv) ? 1 : BigInt(av) < BigInt(bv) ? -1 : 0) : Number(av) - Number(bv);
    return compare * (dashSort === "asc" ? 1 : -1);
  });
}
function renderRankTable() {
  const body = document.getElementById("dash-rank-rows");
  if (!body) return;
  const group = dashReport.breakdowns[dashDimension];
  const rows = sortedRankRows();
  body.innerHTML = rows.length ? rows.map((row, index) => `<tr><td><button class="rank-filter-button" data-rank-index="${index}" title="${t("فیلتر بر اساس")} ${escapeHtml(row.label)}"><bdi>${escapeHtml(row.label)}</bdi></button></td><td><bdi>${formatValue(row.values[group.metric], group.unit)}</bdi> <small>${unitLabel(group.unit)}</small></td><td>${formatValue(row.values.order_count, "count")}</td>${dashComparison && dashReport.period.comparison_available ? `<td>${formatValue(row.previous[group.metric], group.unit)}</td>` : ""}</tr>`).join("") : `<tr><td colspan="4">${t("نتیجه‌ای یافت نشد.")}</td></tr>`;
}

function renderDashboardCharts() {
  const report = dashReport;
  const points = report.series.points;
  for (const card of document.querySelectorAll("[data-dash-metric]")) {
    const metric = getMetric(card.dataset.dashMetric);
    if (points.length) makeChart(`spark-${metric.id}`, { type: "line", data: { labels: points.map(point => point.label), datasets: [{ data: points.map(point => scaledNumber(point.values[metric.id], metric.unit)), borderColor: DASH_COLORS.primary, borderWidth: 1.5, pointRadius: 0, tension: .25, fill: false }] }, options: { responsive: true, maintainAspectRatio: false, animation: false, events: [], plugins: { legend: { display: false }, tooltip: { enabled: false } }, scales: { x: { display: false }, y: { display: false } } } });
  }
  const metric = getMetric(dashSelected);
  if (metric && points.length) {
    const datasets = [{ label: t("دوره جاری"), data: points.map(point => scaledNumber(point.values[metric.id], metric.unit)), borderColor: DASH_COLORS.primary, backgroundColor: dashChartType === "bar" ? DASH_COLORS.primary : "#18785f13", borderWidth: 2, pointRadius: points.length < 25 ? 3 : 1.5, tension: .22, fill: dashChartType === "line" }];
    if (dashComparison && report.period.comparison_available) datasets.push({ label: t("دوره قبل"), data: points.map(point => scaledNumber(point.previous[metric.id], metric.unit)), borderColor: DASH_COLORS.compare, backgroundColor: DASH_COLORS.light, borderDash: [5, 4], borderWidth: 2, pointRadius: 2, tension: .22 });
    const options = chartOptions(metric.unit);
    options.plugins.tooltip.callbacks.title = context => dashDate(isPersian ? points[context[0].dataIndex].label : points[context[0].dataIndex].date);
    options.plugins.tooltip.callbacks.label = context => `${context.dataset.label} (${persianDigits(context.datasetIndex ? (isPersian ? points[context.dataIndex].previous_label : points[context.dataIndex].previous_date) : (isPersian ? points[context.dataIndex].label : points[context.dataIndex].date))}) ${context.raw === null ? t("بدون داده") : formatValue((context.datasetIndex ? points[context.dataIndex].previous : points[context.dataIndex].values)[metric.id], metric.unit)} ${unitLabel(metric.unit)}`;
    makeChart("performance-chart", { type: dashChartType, data: { labels: points.map(point => persianDigits((isPersian ? point.label : point.date).slice(5))), datasets }, options });
  }
  renderRankTable();
  const group = report.breakdowns[dashDimension];
  if (group && document.getElementById("rank-chart")) {
    const rows = sortedRankRows().slice(0, 6);
    const options = chartOptions(group.unit, { indexAxis: "y", onClick: (_, elements) => { if (elements.length) applyDimensionFilter(rows[elements[0].index].key); } });
    options.plugins.legend.display = false;
    options.plugins.tooltip.callbacks.title = context => rows[context[0].dataIndex]?.label || "";
    options.plugins.tooltip.callbacks.label = context => `${formatValue(rows[context.dataIndex].values[group.metric], group.unit)} ${unitLabel(group.unit)}`;
    options.scales = { x: { beginAtZero: true, ticks: { callback: value => dashFormatter.format(value), maxTicksLimit: 5 }, grid: { color: DASH_COLORS.grid } }, y: { grid: { display: false }, ticks: { font: { family: "Vazirmatn", size: 11 } } } };
    makeChart("rank-chart", { type: "bar", data: { labels: rows.map(row => row.label.length > 22 ? row.label.slice(0, 22) + "…" : row.label), datasets: [{ data: rows.map(row => scaledNumber(row.values[group.metric], group.unit)), backgroundColor: DASH_COLORS.primary, borderRadius: 4, maxBarThickness: 24 }] }, options });
  }
  if (document.getElementById("customer-donut")) {
    makeChart("customer-donut", { type: "doughnut", data: { labels: [t("مشتریان جدید"), t("مشتریان بازگشتی")], datasets: [{ data: [getMetric("new_customers").value, getMetric("returning_customers").value], backgroundColor: [DASH_COLORS.primary, DASH_COLORS.gold], borderWidth: 3, borderColor: "#fff" }] }, options: { responsive: true, maintainAspectRatio: false, cutout: "70%", animation: false, plugins: { legend: { position: "right", rtl: isPersian, labels: { font: { family: "Vazirmatn" } } }, tooltip: { rtl: isPersian, callbacks: { label: context => `${context.label} ${dashFormatter.format(context.raw)}` } } } } });
  }
  if (document.getElementById("finance-chart")) {
    const revenue = getMetric("total_sales")?.available ? "total_sales" : "net_revenue";
    const unit = getMetric(revenue).unit;
    makeChart("finance-chart", { type: "bar", data: { labels: points.map(point => persianDigits((isPersian ? point.label : point.date).slice(5))), datasets: [{ label: getMetric(revenue).label, data: points.map(point => scaledNumber(point.values[revenue], unit)), backgroundColor: DASH_COLORS.primary }, { label: getMetric("total_cost").label, data: points.map(point => scaledNumber(point.values.total_cost, unit)), backgroundColor: DASH_COLORS.gold }] }, options: chartOptions(unit, { plugins: { ...chartOptions(unit).plugins, tooltip: { rtl: isPersian, callbacks: { label: context => `${context.dataset.label}: ${formatValue(points[context.dataIndex].values[context.datasetIndex ? "total_cost" : revenue], unit)} ${unitLabel(unit)}` } } } }) });
  }
}

function applyDimensionFilter(value) { if (!dashDimension || !value) return; clearRankSearch(); dashQuery.dimension = dashDimension; dashQuery.value = value; dashSearch = ""; refreshDashboard(true); }

function renderCalendar() {
  if (!dashCalendar) return;
  const box = document.getElementById("dash-calendar");
  const { year, month } = dashCalendar;
  const first = jalaliToDate(year, month, 1);
  if (!first) { box.hidden = true; return; }
  const offset = (first.getUTCDay() + 1) % 7;
  const count = month <= 6 ? 31 : month <= 11 ? 30 : jalaliToDate(year, month, 30) ? 30 : 29;
  box.innerHTML = `<div class="calendar-head"><button data-calendar-shift="-1" aria-label="${t("ماه قبل")}">›</button><strong>${monthNames[month - 1]} ${persianDigits(year)}</strong><button data-calendar-shift="1" aria-label="${t("ماه بعد")}">‹</button><button data-calendar-close aria-label="${t("بستن تقویم")}">×</button></div><div class="calendar-grid">${[t("ش"), t("ی"), t("د"), t("س"), t("چ"), t("پ"), t("ج")].map(day => `<span>${day}</span>`).join("")}${Array.from({ length: offset }, () => "<span></span>").join("")}${Array.from({ length: count }, (_, index) => `<button type="button" data-calendar-day="${index + 1}">${persianDigits(index + 1)}</button>`).join("")}</div>`;
  box.hidden = false;
}

function openCalendar(inputId) {
  const input = document.getElementById(inputId);
  const match = latinDigits(input.value).match(/^(\d{4})\/(\d{1,2})\/(\d{1,2})$/);
  const current = jalaliParts(new Date());
  dashCalendar = { inputId, year: match ? Number(match[1]) : current.year, month: match ? Math.min(12, Math.max(1, Number(match[2]))) : current.month };
  renderCalendar();
}

function changePreset(preset) {
  if (!preset || !dashReport.period.coverage_end) return;
  delete dashQuery.start;
  delete dashQuery.end;
  delete dashQuery.calendar;
  dashDraft = {};
  dashQuery.preset = preset;
  refreshDashboard(true);
}

function optionList(options, value) { return options.map(([key, label]) => `<option value="${escapeHtml(key)}" ${String(value ?? "") === String(key) ? "selected" : ""}>${escapeHtml(label)}</option>`).join(""); }
function renderDashboardSettings() {
  const report = dashReport;
  if (!report) return;
  const cfg = report.config;
  const datasetOptions = [["", t("تشخیص خودکار")], ...report.datasets.map(dataset => [dataset.id, dataset.name])];
  const selectedFact = report.datasets.find(dataset => dataset.id === (cfg.dataset_id || report.dataset?.id));
  const expenses = [["", t("انتخاب نشده")], ...(selectedFact?.columns || []).filter(column => ["INTEGER", "REAL"].includes(column.type)).map(column => [column.name, column.label])];
  dashboardSettingsRoot().innerHTML = `<form id="dashboard-config-form" class="dashboard-settings-form"><div class="dashboard-settings-grid"><label>${t("منبع اصلی گزارش")}<select name="dataset_id">${optionList(datasetOptions, cfg.dataset_id)}</select></label><label>${t("واحد نمایش مبلغ")}<select name="display_currency">${optionList([["toman", t("تومان")], ["rial", t("ریال")]], cfg.display_currency)}</select></label><label>${t("به‌روزرسانی داشبورد")}<select name="poll_seconds">${optionList([[15, t("هر ۱۵ ثانیه")], [30, t("هر ۳۰ ثانیه")], [60, t("هر دقیقه")], [120, t("هر ۲ دقیقه")], [300, t("هر ۵ دقیقه")]], cfg.poll_seconds)}</select></label></div><details class="dashboard-advanced"><summary>${t("تعریف مبلغ، هزینه و جدول‌های مرتبط")}</summary><div class="dashboard-settings-grid"><label>${t("مبلغ فروش در فایل")}<select name="amount_grain">${optionList([["auto", t("تشخیص خودکار")], ["line", t("مبلغ هر قلم / سطر")], ["invoice", t("مبلغ کل هر فاکتور (ممکن است تکرار شود)")]], cfg.amount_grain)}</select><small>${t("برای فاکتورهای چندقلمی، نوع مبلغ را تأیید کنید.")}</small></label><label>${t("تعریف درآمد خالص")}<select name="net_mode">${optionList([["auto", t("بر اساس تعریف معتبر موجود")], ["none", t("تعریف نشده")], ["already_net", t("مبلغ از قبل خالص است")], ["completed", t("فقط سفارش‌های تکمیل‌شده")], ["separate", t("درآمد خالص در ستونی جداگانه است")]], cfg.net_mode)}</select></label><label>${t("ستون جداگانه درآمد خالص")}<select name="net_amount_column">${optionList(expenses, cfg.net_amount_column)}</select></label><label>${t("مقدار وضعیت سفارش تکمیل‌شده")}<input name="completed_status" maxlength="100" value="${escapeHtml(cfg.completed_status)}" dir="auto"></label><label>${t("تعریف هزینه")}<select name="cost_mode">${optionList([["auto", t("تشخیص بر اساس ستون‌ها")], ["recorded", t("هزینه ثبت‌شده")], ["cogs_total", t("بهای تمام‌شده هر رکورد")], ["cogs_unit", t("بهای تمام‌شده هر واحد کالا")], ["all_expenses", t("مجموع تمام هزینه‌ها")]], cfg.cost_mode)}</select></label><label>${t("واحد مبلغ منابع قدیمی")}<select name="legacy_currency">${optionList([["unspecified", t("مشخص نشده")], ["rial", t("ریال")], ["toman", t("تومان")]], cfg.legacy_currency)}</select><small>${t("تنها برای ستون‌هایی که واحد تأییدشده ندارند.")}</small></label><label>${t("ستون هزینه‌های تکمیلی")}<select name="operating_expense_column">${optionList(expenses, cfg.operating_expense_column)}</select></label><label>${t("جدول مرجع محصولات")}<select name="product_dataset_id">${optionList(datasetOptions, cfg.product_dataset_id)}</select></label><label>${t("جدول مرجع مشتریان")}<select name="customer_dataset_id">${optionList(datasetOptions, cfg.customer_dataset_id)}</select></label></div><label class="wizard-check"><input name="all_expenses_confirmed" type="checkbox" ${cfg.all_expenses_confirmed ? "checked" : ""}> ${t("تأیید می‌کنم تمام هزینه‌های مستقیم، عملیاتی، مالیاتی و مالی موردنیاز برای محاسبه سود خالص در داده موجودند.")}</label><p class="field-hint">${t("داده‌های منبع و روابط جدول‌ها پیش از محاسبه اعتبارسنجی می‌شوند.")}</p></details><details class="dashboard-metric-definitions"><summary>${t("تعریف و وضعیت شاخص‌ها")}</summary>${report.metrics.map(metric => `<div class="metric-definition-row"><strong>${escapeHtml(metric.label)}<br><span>${metric.available ? t("✓ قابل محاسبه") : t("داده یا تعریف کافی نیست")}</span></strong><span>${escapeHtml(metric.description)}${metric.reason ? `<small>${escapeHtml(metric.reason)}</small>` : ""}</span></div>`).join("")}</details>${report.relationships.length ? `<details class="dashboard-metric-definitions"><summary>${t("ارتباط معتبر منابع")}</summary>${report.relationships.map(relation => `<div class="metric-definition-row"><strong>${relation.dimension === "product" ? t("محصولات") : t("مشتریان")}</strong><span>${escapeHtml(report.datasets.find(dataset => dataset.id === relation.dimension_dataset_id)?.name || "")} · ${relation.cardinality === "many_to_one" ? t("چند رکورد با یک مرجع یکتا") : t("یک رکورد با یک مرجع یکتا")}</span></div>`).join("")}</details>` : ""}<button class="btn btn-primary" type="submit">${t("ذخیره تنظیمات داشبورد")}</button><p id="dash-config-message" class="status-msg" role="status"></p></form>`;
}

async function saveDashboardSettings(form) {
  const fields = new FormData(form);
  const cfg = {};
  for (const [key, value] of fields.entries()) cfg[key] = value;
  for (const key of ["dataset_id", "product_dataset_id", "customer_dataset_id"]) cfg[key] = cfg[key] ? Number(cfg[key]) : null;
  cfg.poll_seconds = Number(cfg.poll_seconds);
  cfg.operating_expense_column = cfg.operating_expense_column || null;
  cfg.net_amount_column = cfg.net_mode === "separate" ? cfg.net_amount_column || null : null;
  if ((cfg.operating_expense_column || cfg.net_amount_column) && !cfg.dataset_id) cfg.dataset_id = dashReport?.dataset?.id || null;
  cfg.all_expenses_confirmed = fields.has("all_expenses_confirmed");
  const generation = workspaceGeneration;
  const button = form.querySelector("[type=submit]"); button.disabled = true;
  const message = document.getElementById("dash-config-message"); message.textContent = t("در حال ذخیره…");
  try {
    await fetchJson(`${API_BASE}/metrics/config?${workspaceQuery()}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cfg) });
    if (generation !== workspaceGeneration) return;
    dashSettingsDirty = false; dashQuery = {}; dashSelected = null; dashDimension = null;
    await refreshDashboard(true);
    const updated = document.getElementById("dash-config-message"); if (updated) { updated.textContent = t("تنظیمات ذخیره شد."); updated.className = "status-msg ok"; }
  } catch (error) { if (generation === workspaceGeneration) { message.textContent = error.message; message.className = "status-msg err"; } }
  finally { button.disabled = false; }
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("assistant-dashboard-scope").addEventListener("change", updateAssistantScope);
  dashboardRoot().addEventListener("click", event => {
    const target = event.target.closest("button");
    if (!target) return;
    const data = target.dataset;
    if (data.dashRetry !== undefined) refreshDashboard(true);
    if (data.toggleRange !== undefined) { dashRangeOpen = !dashRangeOpen; renderDashboard(); }
    if (data.dashMetric) { dashSelected = data.dashMetric; renderDashboard(); }
    if (data.chartType) { dashChartType = data.chartType; renderDashboard(); }
    if (data.dashDimension) { clearRankSearch(); dashDimension = data.dashDimension; dashSearch = ""; dashSort = "desc"; renderDashboard(); }
    if (data.dashSort) { dashSort = data.dashSort; renderDashboard(); }
    if (data.rankIndex !== undefined) { const row = sortedRankRows()[Number(data.rankIndex)]; if (row) applyDimensionFilter(row.key); }
    if (data.clearFilter !== undefined) { delete dashQuery.dimension; delete dashQuery.value; refreshDashboard(true); }
    if (target.id === "dash-apply-range") {
      const start = latinDigits(document.getElementById("dash-start").value), end = latinDigits(document.getElementById("dash-end").value);
      delete dashQuery.preset;
      dashRangeOpen = false;
      dashQuery = { ...dashQuery, start, end, calendar: isPersian ? "jalali" : "gregorian" }; refreshDashboard(true);
    }
    if (data.calendarFor) openCalendar(data.calendarFor);
    if (data.calendarShift && dashCalendar) {
      dashCalendar.month += Number(data.calendarShift);
      if (dashCalendar.month < 1) { dashCalendar.year--; dashCalendar.month = 12; }
      if (dashCalendar.month > 12) { dashCalendar.year++; dashCalendar.month = 1; }
      renderCalendar();
    }
    if (data.calendarDay && dashCalendar) {
      const { year, month, inputId } = dashCalendar;
      dashDraft[inputId] = persianDigits(`${year}/${String(month).padStart(2, "0")}/${String(data.calendarDay).padStart(2, "0")}`);
      document.getElementById(inputId).value = dashDraft[inputId];
      document.getElementById("dash-calendar").hidden = true; dashCalendar = null;
    }
    if (data.calendarClose !== undefined) { document.getElementById("dash-calendar").hidden = true; dashCalendar = null; }
  });
  dashboardRoot().addEventListener("change", event => {
    if (event.target.id === "dash-preset") changePreset(event.target.value);
    if (event.target.id === "dash-rank-metric") { dashQuery.rank_metric = event.target.value; dashSearch = ""; clearRankSearch(); refreshDashboard(true); }
    if (event.target.id === "dash-compare") { dashComparison = event.target.checked; renderDashboard(); }
  });
  dashboardRoot().addEventListener("input", event => { if (event.target.id === "dash-search") { dashSearch = event.target.value; clearRankSearch(); destroyDashCharts(); renderDashboardCharts(); const group = dashReport?.breakdowns[dashDimension]; if (dashSearch.trim() && group?.total_groups > group.rows.length) { dashSearchTimer = setTimeout(searchAllRanks, 350); } } });
  dashboardRoot().addEventListener("input", event => {
    if (event.target.id === "dash-start" || event.target.id === "dash-end") dashDraft[event.target.id] = event.target.value;
  });
  dashboardSettingsRoot().addEventListener("input", () => { dashSettingsDirty = true; });
  dashboardSettingsRoot().addEventListener("change", event => {
    dashSettingsDirty = true;
    if (event.target.name === "dataset_id") {
      const dataset = dashReport?.datasets.find(item => item.id === (Number(event.target.value) || dashReport.dataset?.id));
      const select = event.target.form.elements.operating_expense_column;
      const options = optionList([["", t("انتخاب نشده")], ...(dataset?.columns || []).filter(column => ["INTEGER", "REAL"].includes(column.type)).map(column => [column.name, column.label])], "");
      select.innerHTML = options;
      event.target.form.elements.net_amount_column.innerHTML = options;
    }
  });
  dashboardSettingsRoot().addEventListener("submit", event => { if (event.target.id === "dashboard-config-form") { event.preventDefault(); saveDashboardSettings(event.target); } });
  document.addEventListener("visibilitychange", () => { if (document.hidden) clearTimeout(dashTimer); else if (workspaceId) pollDashboard(); });
});
