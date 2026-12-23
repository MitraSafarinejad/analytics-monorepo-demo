/* Shared dashboard views, date filters, and read-only metric requests. */
const dashboardPages = ["overview", "sales", "finance", "customers", "products"];
const dashboardRoot = () => document.getElementById("dashboard-content");
const dashboardSettingsRoot = () => document.getElementById("dashboard-settings");
const dashCharts = new Map();
const dashFormatter = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
const calendarFormatter = new Intl.DateTimeFormat("en-US-u-ca-persian", { timeZone: "Asia/Tehran", year: "numeric", month: "numeric", day: "numeric" });
const dashDateTime = new Intl.DateTimeFormat("fa-IR-u-ca-persian", { timeZone: "Asia/Tehran", dateStyle: "medium", timeStyle: "short" });
const monthNames = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"];
const DASH_COLORS = { primary: "#18785f", compare: "#9aa9a1", ink: "#243c34", grid: "#e6ece8", negative: "#a63e51", neutral: "#6a7771", light: "#d5e9e0", gold: "#ad8545" };
const stateLabels = { manual: "ورود دستی", scheduled: "همگام‌سازی دوره‌ای", syncing: "در حال همگام‌سازی", stale: "نیاز به به‌روزرسانی", failed: "خطای همگام‌سازی", disconnected: "قطع اتصال", quality: "نیازمند بررسی کیفیت" };
const grainLabels = { day: "روزانه", week: "هفتگی", "30_days": "بازه‌های ۳۰ روزه" };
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
let dashController = null;
let dashStatusController = null;
let dashTimer = null;
let dashError = "";
let dashCatalogSignature = null;
let dashCalendar = null;
let dashRangeOpen = false;
let dashDraft = {};
let dashSettingsDirty = false;

function getMetric(id) { return dashReport?.metrics.find(metric => metric.id === id); }
function unitLabel(unit) { return unit === "rial" ? (dashReport?.config.display_currency === "rial" ? "ریال" : "تومان") : unit === "percent" ? "درصد" : unit === "quantity" ? "عدد" : unit === "unspecified" ? "واحد ثبت‌شده" : ""; }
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
      return (number < 0n && whole === 0n ? "−" : "") + dashFormatter.format(whole) + (remainder ? `٫${dashFormatter.format(remainder)}` : "");
    }
    return dashFormatter.format(number);
  }
  const numeric = scaledNumber(value, unit);
  return Number.isFinite(numeric) ? dashFormatter.format(numeric) : "—";
}
function persianDigits(value) { return String(value ?? "").replace(/\d/g, digit => "۰۱۲۳۴۵۶۷۸۹"[Number(digit)]); }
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
function resetDashboard() {
  dashController?.abort(); dashController = null;
  dashStatusController?.abort(); dashStatusController = null;
  clearTimeout(dashTimer);
  destroyDashCharts();
  dashReport = null; dashQuery = {}; dashSelected = null; dashDimension = null; dashError = ""; dashCatalogSignature = null; dashCalendar = null; dashSettingsDirty = false;
  dashSort = "desc"; dashSearch = ""; dashComparison = true; dashRangeOpen = false; dashDraft = {};
  dashboardRoot().innerHTML = '<div class="dashboard-loading" role="status">در حال دریافت شاخص‌ها…</div>';
  dashboardSettingsRoot().innerHTML = '<p class="empty-hint">در حال دریافت تنظیمات…</p>';
  document.querySelectorAll("[data-analytical-nav]").forEach(link => link.setAttribute("aria-disabled", "true"));
}

function dashboardPageChanged(page) {
  dashVisiblePage = page;
  if (dashboardPages.includes(page)) {
    if (dashPage !== page) { dashPage = page; dashSelected = null; dashDimension = null; dashSearch = ""; dashSort = "desc"; }
    if (dashReport) renderDashboard();
    else if (workspaceId) refreshDashboard();
  } else {
    destroyDashCharts();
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
      dashError = "دریافت وضعیت به‌روزرسانی ناموفق بود.";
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
  if (dashboardPages.includes(dashVisiblePage) && firstLoad) dashboardRoot().innerHTML = '<div class="dashboard-loading" role="status"><span class="spinner"></span> در حال محاسبه شاخص‌ها…</div>';
  try {
    const data = await fetchJson(`${API_BASE}/metrics/dashboard?${query}`, { signal: controller.signal });
    if (generation !== workspaceGeneration || controller.signal.aborted || dashController !== controller) return;
    dashReport = data;
    if (force) dashDraft = {};
    document.querySelectorAll("[data-analytical-nav]").forEach(link => {
      const enabled = Boolean(data.pages[link.dataset.pageLink]?.length);
      link.setAttribute("aria-disabled", String(!enabled));
      link.title = enabled ? "" : "اطلاعات کافی برای این بخش وجود ندارد";
    });
    if (!dashSettingsDirty) renderDashboardSettings();
    if (dashboardPages.includes(dashVisiblePage)) renderDashboard();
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
  if (metric.change === null) return '<span class="kpi-no-change">مقایسه در دسترس نیست</span>';
  const up = Number(metric.change) > 0, down = Number(metric.change) < 0;
  const positive = metric.id === "total_cost" ? down : up;
  const tone = !up && !down ? "neutral" : positive ? "positive" : "negative";
  const sign = up ? "+" : down ? "−" : "";
  const deltaUnit = metric.unit === "percent" ? "واحد درصد" : unitLabel(metric.unit);
  const absolute = typeof metric.change === "string" ? metric.change.replace(/^-/,"") : Math.abs(metric.change);
  const change = metric.change_percent === null ? `${sign}${formatValue(absolute, metric.unit)} ${deltaUnit}` : `${sign}${formatValue(Math.abs(Number(metric.change_percent)), "percent")}٪`;
  return `<span class="kpi-delta ${tone}"><span aria-hidden="true">${up ? "↗" : down ? "↘" : "—"}</span> <bdi>${change}</bdi></span><span class="kpi-absolute">${metric.change_percent === null ? "تغییر مطلق" : `<bdi>${sign}${formatValue(absolute, metric.unit)}</bdi> ${deltaUnit}`}</span>`;
}

function metricCard(metric) {
  const selected = metric.id === dashSelected;
  return `<button class="kpi-card ${selected ? "is-selected" : ""}" type="button" data-dash-metric="${metric.id}" aria-pressed="${selected}" title="${escapeHtml(metric.description)}"><span class="kpi-title">${escapeHtml(metric.label)}<span class="kpi-info" aria-hidden="true">ⓘ</span></span><span class="kpi-value" data-kpi-value="${metric.id}"><bdi>${formatValue(metric.value, metric.unit)}</bdi><small>${unitLabel(metric.unit)}</small></span><span class="kpi-foot">${comparisonText(metric)}</span><span class="sparkline-wrap"><canvas id="spark-${metric.id}" aria-hidden="true"></canvas></span></button>`;
}

function renderDateFilters(report) {
  const p = report.period;
  return `<div class="dash-filter-panel ${dashRangeOpen ? "range-open" : ""}"><div class="dash-filter-main"><div class="dash-date-preset"><label for="dash-preset">بازه زمانی</label><select id="dash-preset" ${p.start ? "" : "disabled"}>${optionList([["","بازه انتخابی"],["7","۷ روز اخیر داده‌ها"],["30","۳۰ روز اخیر داده‌ها"],["90","۹۰ روز اخیر داده‌ها"],["month","ماه شمسی جاری"],["all","تمام داده‌ها"]], p.preset || "")}</select></div><button type="button" class="dash-custom-toggle btn btn-ghost btn-sm" data-toggle-range aria-expanded="${dashRangeOpen}" ${p.start ? "" : "disabled"}>بازه دلخواه ▾</button><div class="dash-date-field"><label for="dash-start">از تاریخ شمسی</label><div class="date-input-wrap"><input id="dash-start" inputmode="numeric" dir="ltr" value="${escapeHtml(dashDraft["dash-start"] ?? dateInputValue(p.start_jalali))}" placeholder="۱۴۰۵/۰۱/۰۱" ${p.start ? "" : "disabled"}><button type="button" class="calendar-button" data-calendar-for="dash-start" aria-label="تقویم تاریخ شروع" ${p.start ? "" : "disabled"}>▦</button></div></div><div class="dash-date-field"><label for="dash-end">تا تاریخ شمسی</label><div class="date-input-wrap"><input id="dash-end" inputmode="numeric" dir="ltr" value="${escapeHtml(dashDraft["dash-end"] ?? dateInputValue(p.requested_end_jalali))}" placeholder="۱۴۰۵/۰۱/۳۰" ${p.start ? "" : "disabled"}><button type="button" class="calendar-button" data-calendar-for="dash-end" aria-label="تقویم تاریخ پایان" ${p.start ? "" : "disabled"}>▦</button></div></div><button class="btn btn-primary btn-sm dash-apply-range" id="dash-apply-range" ${p.start ? "" : "disabled"}>اعمال بازه</button><label class="dash-compare"><input id="dash-compare" type="checkbox" ${dashComparison ? "checked" : ""} ${p.start ? "" : "disabled"}> مقایسه با دوره قبل</label></div><div class="dash-calendar" id="dash-calendar" hidden></div><div class="dash-filter-caption">${p.start ? `<span>دوره جاری ${dashDate(p.start_jalali)} تا ${dashDate(p.end_jalali)}</span>${dashComparison ? `<span>دوره قبل ${dashDate(p.previous_start_jalali)} تا ${dashDate(p.previous_end_jalali)}${p.comparison_available ? "" : " (داده کافی نیست)"}</span>` : ""}${p.incomplete ? '<span class="dash-warning-text">◷ دوره ناقص، مقایسه هم‌مدت</span>' : ""}${p.coverage_incomplete ? '<span class="dash-warning-text">پوشش کامل بازه در داده موجود نیست.</span>' : ""}` : '<span>نمایش کل داده‌ها، تاریخ معتبر برای فیلتر در دسترس نیست.</span>'}${report.filter ? `<button class="dash-filter-chip" data-clear-filter>فیلتر فعال: ${escapeHtml(report.filter.label)} ×</button>` : ""}</div></div>`;
}

function renderInsight(item) {
  if (["failed", "stale", "quality"].includes(item.kind)) return `<div class="insight-row warning"><span class="insight-symbol">!</span><p><strong dir="auto">${escapeHtml(item.label)}</strong><span>${item.kind === "failed" ? "آخرین همگام‌سازی با خطا روبه‌رو شده است." : item.kind === "quality" ? "بعضی سطرها نیازمند بررسی کیفیت هستند." : "از زمان به‌روزرسانی برنامه‌ریزی‌شده گذشته است."}</span></p></div>`;
  const negative = item.percent < 0;
  return `<div class="insight-row ${negative ? "negative" : "positive"}"><span class="insight-symbol">${negative ? "↘" : "↗"}</span><p><strong dir="auto">${escapeHtml(item.label)}</strong><span>${dashFormatter.format(Math.abs(item.percent))}٪ ${negative ? "کاهش" : "افزایش"} ${item.kind === "historical_change" ? "نسبت به میانه ۳ بازه گذشته" : "نسبت به دوره قبل"}</span></p></div>`;
}

function insightsPanel(report) {
  const visibleInsights = dashComparison ? report.insights : report.insights.filter(item => ["failed", "stale", "quality"].includes(item.kind));
  return `<aside class="dash-panel insight-panel"><div class="panel-heading"><div><h2>نکات مهم کسب‌وکار</h2><p>بر اساس تغییرات مشاهده‌شده</p></div><span class="panel-symbol" aria-hidden="true">◇</span></div><div class="insight-list">${visibleInsights.length ? visibleInsights.map(renderInsight).join("") : '<div class="insight-empty"><span aria-hidden="true">✓</span><p>در این بازه تغییر معناداری با داده کافی تشخیص داده نشد.</p></div>'}</div>${report.warnings.length ? `<details class="dash-warnings"><summary>بررسی کیفیت داده (${dashFormatter.format(report.warnings.length)})</summary><ul>${report.warnings.map(warning => `<li>${escapeHtml(warning)}</li>`).join("")}</ul></details>` : ""}</aside>`;
}

function statusPanel(report) {
  return `<section class="dash-panel dash-status-panel"><div class="panel-heading"><div><h2>وضعیت منابع داده</h2><p>آخرین ورود موفق هر منبع</p></div><a class="dash-text-link" href="#datasets">مدیریت منابع ‹</a></div>${report.status.sources.length ? `<div class="status-list">${report.status.sources.map(source => `<div class="dash-source-row"><span class="source-dot ${source.state}"></span><div class="dash-source-name"><strong dir="auto">${escapeHtml(source.name)}</strong><span>${source.kind === "sheets" ? "Google Sheets" : source.kind === "excel" ? "Excel" : "CSV"}</span></div><span class="source-status-label ${source.state}">${stateLabels[source.state] || "نامشخص"}</span><span class="dash-source-time">${timestamp(source.last_success_at)}</span>${source.last_error ? `<small class="dash-status-error">${escapeHtml(source.last_error)}</small>` : ""}</div>`).join("")}</div>` : '<p class="empty-hint">منبع داده‌ای ثبت نشده است.</p>'}</section>`;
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
  return `<section class="dash-panel breakdown-panel"><div class="panel-heading"><div><h2>عملکرد به تفکیک ${escapeHtml(group.label)}</h2><p>${escapeHtml(metric?.label || "عملکرد")} در دوره جاری</p></div><div class="dash-tabs">${dimensions.map(key => `<button type="button" data-dash-dimension="${key}" aria-pressed="${dashDimension === key}">${escapeHtml(report.breakdowns[key].label)}</button>`).join("")}</div></div><div class="breakdown-layout"><div class="rank-chart-side"><div class="rank-chart-heading"><h3>${dashSort === "asc" ? "کمترین عملکرد" : "بیشترین عملکرد"}</h3><button type="button" class="dash-text-link" data-dash-sort="${dashSort === "asc" ? "desc" : "asc"}">${dashSort === "asc" ? "نمایش بیشترین" : "نمایش کمترین"}</button></div><div class="rank-canvas"><canvas id="rank-chart" role="img" aria-label="نمودار رتبه‌بندی ${escapeHtml(group.label)}"></canvas></div></div><div class="rank-table-side"><div class="rank-table-toolbar"><label class="visually-hidden" for="dash-search">جستجو</label><input class="search-input" id="dash-search" placeholder="جستجوی ${escapeHtml(group.label)}…" value="${escapeHtml(dashSearch)}"><span>${dashFormatter.format(group.total_groups)} مورد</span></div><div class="rank-table-scroll"><table class="dash-table"><thead><tr><th>${escapeHtml(group.label)}</th><th><button type="button" data-dash-sort="${dashSort === "asc" ? "desc" : "asc"}">${escapeHtml(metric?.label || "مقدار")} ${dashSort === "asc" ? "↑" : "↓"}</button></th><th>تعداد سفارش</th></tr></thead><tbody id="dash-rank-rows"></tbody></table></div>${group.total_groups > group.rows.length ? '<p class="field-hint">نمایش گروه‌های بالا و پایین رتبه‌بندی</p>' : ""}</div></div></section>`;
}

function extraPanel(report) {
  const metric = getMetric("new_customers"), returning = getMetric("returning_customers");
  if (dashPage === "customers" && metric?.value !== null && metric?.value !== undefined && returning?.value !== null && returning?.value !== undefined && Number(metric.value) + Number(returning.value) > 0) {
    return `<section class="dash-panel extra-panel"><div class="panel-heading"><div><h2>ترکیب مشتریان</h2><p>بر اساس اولین خرید مشاهده‌شده در داده‌های موجود</p></div></div><div class="extra-chart-wrap"><canvas id="customer-donut" role="img" aria-label="نسبت مشتریان جدید و بازگشتی"></canvas></div></section>`;
  }
  if (dashPage === "finance" && getMetric("total_cost")?.available && (getMetric("net_revenue")?.available || getMetric("total_sales")?.available) && report.series.points.length && getMetric("total_cost")?.unit === (getMetric("net_revenue")?.available ? getMetric("net_revenue").unit : getMetric("total_sales").unit)) {
    return `<section class="dash-panel extra-panel"><div class="panel-heading"><div><h2>درآمد و هزینه</h2><p>مقایسه روند مبالغ در واحد یکسان</p></div></div><div class="extra-chart-wrap"><canvas id="finance-chart" role="img" aria-label="نمودار مقایسه درآمد و هزینه"></canvas></div></section>`;
  }
  return "";
}

function renderDashboard() {
  destroyDashCharts(); dashCalendar = null;
  const report = dashReport;
  if (!report) {
    dashboardRoot().innerHTML = `<div class="dashboard-empty"><div class="empty-dashboard-mark" aria-hidden="true">▥</div><h1>${dashError ? "دریافت داشبورد ناموفق بود" : "نمای کلی کسب‌وکار"}</h1><p>${escapeHtml(dashError || "در حال دریافت داده‌های شما هستیم.")}</p><button type="button" class="btn btn-primary" data-dash-retry>تلاش مجدد</button></div>`;
    return;
  }
  const currentIds = report.pages[dashPage] || [];
  const cards = currentIds.map(getMetric).filter(Boolean).slice(0, 6);
  if (!cards.some(metric => metric.id === dashSelected)) dashSelected = cards[0]?.id || null;
  const selected = getMetric(dashSelected);
  const empty = !cards.length;
  const primarySource = report.status.sources.find(source => source.dataset_id === report.dataset?.id);
  const dataStatus = report.status.attention_count ? "نیاز به بررسی داده" : report.status.sources.some(source => source.state === "syncing") ? "در حال همگام‌سازی" : report.status.sources.some(source => source.state === "scheduled") ? "به‌روزرسانی دوره‌ای" : report.status.sources.length ? "اطلاعات ثبت‌شده" : "بدون منبع";
  dashboardRoot().innerHTML = `<header class="dash-hero"><div><div class="dash-eyebrow">${escapeHtml(report.workspace_name === "Default Workspace" ? "کسب‌وکار من" : report.workspace_name)}</div><h1>${escapeHtml(pages[dashPage])}</h1><p>${report.dataset ? `گزارش عملکرد از <strong dir="auto">${escapeHtml(report.dataset.name)}</strong>` : "برای مشاهده عملکرد، منبع داده کسب‌وکار را مشخص کنید."}</p></div><div class="dash-freshness"><span class="dash-fresh-dot ${report.status.attention_count ? "attention" : ""}"></span><div><strong>${dataStatus}</strong><small>آخرین ورود موفق ${timestamp(primarySource?.last_success_at || report.status.last_success_at)}</small></div><button class="btn btn-ghost btn-sm" type="button" data-dash-retry aria-label="به‌روزرسانی داشبورد">↻</button></div></header>${dashError ? `<div class="dash-banner" role="alert">${escapeHtml(dashError)} آخرین داده معتبر نمایش داده می‌شود. <button type="button" data-dash-retry>تلاش مجدد</button></div>` : ""}${renderDateFilters(report)}${empty ? `<div class="dashboard-empty"><div class="empty-dashboard-mark" aria-hidden="true">▥</div><h2>${report.dataset ? "داده کافی برای این بخش وجود ندارد" : "داشبورد شما آماده دریافت داده است"}</h2><p>${report.warnings.length ? escapeHtml(report.warnings[0]) : "با افزودن فایل فروش یا اتصال منبع، شاخص‌های موجود نمایش داده می‌شوند."}</p><div class="dash-empty-actions"><a class="btn btn-primary" href="#datasets">${report.dataset ? "منابع داده" : "افزودن منبع داده"}</a><a class="btn btn-ghost" href="#settings">تعریف شاخص‌ها</a></div></div>` : `<section class="kpi-grid" aria-label="شاخص‌های کلیدی">${cards.map(metricCard).join("")}</section><div class="dash-main-grid"><section class="dash-panel performance-panel"><div class="panel-heading"><div><h2>${escapeHtml(selected?.label || "روند عملکرد")}</h2><p>${selected ? `${escapeHtml(unitLabel(selected.unit))}${report.series.grain ? ` · ${grainLabels[report.series.grain]}` : ""}` : ""}</p></div><div class="dash-tabs chart-type-tabs"><button type="button" data-chart-type="line" aria-pressed="${dashChartType === "line"}">خطی</button><button type="button" data-chart-type="bar" aria-pressed="${dashChartType === "bar"}">میله‌ای</button></div></div><div class="performance-chart-wrap">${report.series.points.length ? '<canvas id="performance-chart" role="img" aria-label="نمودار روند شاخص انتخابی"></canvas>' : '<div class="chart-empty">برای نمایش روند، ستون تاریخ معتبر لازم است.</div>'}</div><p class="chart-note">${escapeHtml(selected?.description || "")}${selected && report.series.points.some(point => point.values[selected.id] === null) ? " · بازه‌های بدون مشاهده خالی نمایش داده می‌شوند." : ""}${report.period.incomplete ? " · داده تا آخرین تاریخ مشاهده‌شده" : ""}</p></section>${insightsPanel(report)}</div>${extraPanel(report)}${breakdownPanel(report)}`}${statusPanel(report)}`;
  renderDashboardCharts();
}

function chartOptions(unit, extra = {}) {
  return { responsive: true, maintainAspectRatio: false, animation: false, locale: "fa-IR", color: DASH_COLORS.ink, font: { family: "Vazirmatn, Tahoma, sans-serif" }, interaction: { mode: "index", intersect: false },
    plugins: { legend: { rtl: true, labels: { usePointStyle: true, boxWidth: 8, padding: 16, font: { family: "Vazirmatn", size: 12 } } }, tooltip: { rtl: true, titleFont: { family: "Vazirmatn" }, bodyFont: { family: "Vazirmatn" }, callbacks: { label: context => `${context.dataset.label || ""} ${context.raw === null ? "بدون داده" : dashFormatter.format(context.parsed.y ?? context.parsed.x ?? context.raw)} ${unitLabel(unit)}` } } },
    scales: { x: { grid: { display: false }, ticks: { maxTicksLimit: 8, maxRotation: 0, font: { family: "Vazirmatn" } } }, y: { beginAtZero: true, grid: { color: DASH_COLORS.grid }, ticks: { callback: value => dashFormatter.format(value), maxTicksLimit: 6, font: { family: "Vazirmatn" } } } }, ...extra };
}

function makeChart(id, config) {
  const canvas = document.getElementById(id);
  if (!canvas || typeof Chart !== "function") return;
  try { const chart = new Chart(canvas, config); dashCharts.set(id, chart); }
  catch { const parent = canvas.parentElement; canvas.remove(); parent.textContent = "نمایش نمودار ممکن نیست."; }
}

function sortedRankRows() {
  const group = dashReport?.breakdowns[dashDimension];
  if (!group) return [];
  const filtered = group.rows.filter(item => !dashSearch || `${item.label} ${item.identifier}`.toLowerCase().includes(dashSearch.toLowerCase()));
  return filtered.sort((a, b) => {
    const av = a.values[group.metric], bv = b.values[group.metric];
    if (av === null) return bv === null ? 0 : 1;
    if (bv === null) return -1;
    return (Number(av) - Number(bv)) * (dashSort === "asc" ? 1 : -1);
  });
}
function renderRankTable() {
  const body = document.getElementById("dash-rank-rows");
  if (!body) return;
  const group = dashReport.breakdowns[dashDimension];
  const rows = sortedRankRows();
  body.innerHTML = rows.length ? rows.map((row, index) => `<tr><td><button class="rank-filter-button" data-rank-index="${index}" title="فیلتر بر اساس ${escapeHtml(row.label)}"><bdi>${escapeHtml(row.label)}</bdi></button></td><td><bdi>${formatValue(row.values[group.metric], group.unit)}</bdi> <small>${unitLabel(group.unit)}</small></td><td>${formatValue(row.values.order_count, "count")}</td></tr>`).join("") : '<tr><td colspan="3">نتیجه‌ای یافت نشد.</td></tr>';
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
    const datasets = [{ label: "دوره جاری", data: points.map(point => scaledNumber(point.values[metric.id], metric.unit)), borderColor: DASH_COLORS.primary, backgroundColor: dashChartType === "bar" ? DASH_COLORS.primary : "#18785f13", borderWidth: 2, pointRadius: points.length < 25 ? 3 : 1.5, tension: .22, fill: dashChartType === "line" }];
    if (dashComparison && report.period.comparison_available) datasets.push({ label: "دوره قبل", data: points.map(point => scaledNumber(point.previous[metric.id], metric.unit)), borderColor: DASH_COLORS.compare, backgroundColor: DASH_COLORS.light, borderDash: [5, 4], borderWidth: 2, pointRadius: 2, tension: .22 });
    const options = chartOptions(metric.unit);
    options.plugins.tooltip.callbacks.title = context => persianDigits(context[0].label);
    options.plugins.tooltip.callbacks.label = context => `${context.dataset.label} (${persianDigits(context.datasetIndex ? points[context.dataIndex].previous_label : points[context.dataIndex].label)}) ${context.raw === null ? "بدون داده" : dashFormatter.format(context.raw)} ${unitLabel(metric.unit)}`;
    makeChart("performance-chart", { type: dashChartType, data: { labels: points.map(point => persianDigits(point.label.slice(5))), datasets }, options });
  }
  renderRankTable();
  const group = report.breakdowns[dashDimension];
  if (group && document.getElementById("rank-chart")) {
    const rows = sortedRankRows().slice(0, 6);
    const options = chartOptions(group.unit, { indexAxis: "y", onClick: (_, elements) => { if (elements.length) applyDimensionFilter(rows[elements[0].index].key); } });
    options.plugins.legend.display = false;
    options.plugins.tooltip.callbacks.title = context => rows[context[0].dataIndex]?.label || "";
    options.plugins.tooltip.callbacks.label = context => `${dashFormatter.format(context.raw)} ${unitLabel(group.unit)}`;
    options.scales = { x: { beginAtZero: true, ticks: { callback: value => dashFormatter.format(value), maxTicksLimit: 5 }, grid: { color: DASH_COLORS.grid } }, y: { grid: { display: false }, ticks: { font: { family: "Vazirmatn", size: 11 } } } };
    makeChart("rank-chart", { type: "bar", data: { labels: rows.map(row => row.label.length > 22 ? row.label.slice(0, 22) + "…" : row.label), datasets: [{ data: rows.map(row => scaledNumber(row.values[group.metric], group.unit)), backgroundColor: DASH_COLORS.primary, borderRadius: 4, maxBarThickness: 24 }] }, options });
  }
  if (document.getElementById("customer-donut")) {
    makeChart("customer-donut", { type: "doughnut", data: { labels: ["مشتریان جدید", "مشتریان بازگشتی"], datasets: [{ data: [getMetric("new_customers").value, getMetric("returning_customers").value], backgroundColor: [DASH_COLORS.primary, DASH_COLORS.gold], borderWidth: 3, borderColor: "#fff" }] }, options: { responsive: true, maintainAspectRatio: false, cutout: "70%", animation: false, plugins: { legend: { position: "right", rtl: true, labels: { font: { family: "Vazirmatn" } } }, tooltip: { rtl: true, callbacks: { label: context => `${context.label} ${dashFormatter.format(context.raw)}` } } } } });
  }
  if (document.getElementById("finance-chart")) {
    const revenue = getMetric("net_revenue")?.available ? "net_revenue" : "total_sales";
    const unit = getMetric(revenue).unit;
    makeChart("finance-chart", { type: "bar", data: { labels: points.map(point => persianDigits(point.label.slice(5))), datasets: [{ label: getMetric(revenue).label, data: points.map(point => scaledNumber(point.values[revenue], unit)), backgroundColor: DASH_COLORS.primary }, { label: "هزینه", data: points.map(point => scaledNumber(point.values.total_cost, unit)), backgroundColor: DASH_COLORS.gold }] }, options: chartOptions(unit) });
  }
}

function applyDimensionFilter(value) { if (!dashDimension || !value) return; dashQuery.dimension = dashDimension; dashQuery.value = value; dashSearch = ""; refreshDashboard(true); }

function renderCalendar() {
  if (!dashCalendar) return;
  const box = document.getElementById("dash-calendar");
  const { year, month } = dashCalendar;
  const first = jalaliToDate(year, month, 1);
  if (!first) { box.hidden = true; return; }
  const offset = (first.getUTCDay() + 1) % 7;
  const count = month <= 6 ? 31 : month <= 11 ? 30 : jalaliToDate(year, month, 30) ? 30 : 29;
  box.innerHTML = `<div class="calendar-head"><button data-calendar-shift="-1" aria-label="ماه قبل">›</button><strong>${monthNames[month - 1]} ${persianDigits(year)}</strong><button data-calendar-shift="1" aria-label="ماه بعد">‹</button><button data-calendar-close aria-label="بستن تقویم">×</button></div><div class="calendar-grid">${["ش", "ی", "د", "س", "چ", "پ", "ج"].map(day => `<span>${day}</span>`).join("")}${Array.from({ length: offset }, () => "<span></span>").join("")}${Array.from({ length: count }, (_, index) => `<button type="button" data-calendar-day="${index + 1}">${persianDigits(index + 1)}</button>`).join("")}</div>`;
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
  const datasetOptions = [["", "تشخیص خودکار"], ...report.datasets.map(dataset => [dataset.id, dataset.name])];
  const selectedFact = report.datasets.find(dataset => dataset.id === (cfg.dataset_id || report.dataset?.id));
  const expenses = [["", "انتخاب نشده"], ...(selectedFact?.columns || []).filter(column => ["INTEGER", "REAL"].includes(column.type)).map(column => [column.name, column.label])];
  dashboardSettingsRoot().innerHTML = `<form id="dashboard-config-form" class="dashboard-settings-form"><div class="dashboard-settings-grid"><label>منبع اصلی گزارش<select name="dataset_id">${optionList(datasetOptions, cfg.dataset_id)}</select></label><label>واحد نمایش مبلغ<select name="display_currency">${optionList([["toman", "تومان"], ["rial", "ریال"]], cfg.display_currency)}</select></label><label>به‌روزرسانی داشبورد<select name="poll_seconds">${optionList([[15, "هر ۱۵ ثانیه"], [30, "هر ۳۰ ثانیه"], [60, "هر دقیقه"], [120, "هر ۲ دقیقه"], [300, "هر ۵ دقیقه"]], cfg.poll_seconds)}</select></label></div><details class="dashboard-advanced"><summary>تعریف مبلغ، هزینه و جدول‌های مرتبط</summary><div class="dashboard-settings-grid"><label>مبلغ فروش در فایل<select name="amount_grain">${optionList([["auto", "تشخیص خودکار"], ["line", "مبلغ هر قلم / سطر"], ["invoice", "مبلغ کل هر فاکتور (ممکن است تکرار شود)"]], cfg.amount_grain)}</select><small>برای فاکتورهای چندقلمی، نوع مبلغ را تأیید کنید.</small></label><label>تعریف درآمد خالص<select name="net_mode">${optionList([["auto", "بر اساس تعریف معتبر موجود"], ["none", "تعریف نشده"], ["already_net", "مبلغ از قبل خالص است"], ["completed", "فقط سفارش‌های تکمیل‌شده"], ["separate", "درآمد خالص در ستونی جداگانه است"]], cfg.net_mode)}</select></label><label>ستون جداگانه درآمد خالص<select name="net_amount_column">${optionList(expenses, cfg.net_amount_column)}</select></label><label>مقدار وضعیت سفارش تکمیل‌شده<input name="completed_status" maxlength="100" value="${escapeHtml(cfg.completed_status)}" dir="auto"></label><label>تعریف هزینه<select name="cost_mode">${optionList([["auto", "تشخیص بر اساس ستون‌ها"], ["recorded", "هزینه ثبت‌شده"], ["cogs_total", "بهای تمام‌شده هر رکورد"], ["cogs_unit", "بهای تمام‌شده هر واحد کالا"], ["all_expenses", "مجموع تمام هزینه‌ها"]], cfg.cost_mode)}</select></label><label>واحد مبلغ منابع قدیمی<select name="legacy_currency">${optionList([["unspecified", "مشخص نشده"], ["rial", "ریال"], ["toman", "تومان"]], cfg.legacy_currency)}</select><small>تنها برای ستون‌هایی که واحد تأییدشده ندارند.</small></label><label>ستون هزینه‌های تکمیلی<select name="operating_expense_column">${optionList(expenses, cfg.operating_expense_column)}</select></label><label>جدول مرجع محصولات<select name="product_dataset_id">${optionList(datasetOptions, cfg.product_dataset_id)}</select></label><label>جدول مرجع مشتریان<select name="customer_dataset_id">${optionList(datasetOptions, cfg.customer_dataset_id)}</select></label></div><label class="wizard-check"><input name="all_expenses_confirmed" type="checkbox" ${cfg.all_expenses_confirmed ? "checked" : ""}> تأیید می‌کنم تمام هزینه‌های مستقیم، عملیاتی، مالیاتی و مالی موردنیاز برای محاسبه سود خالص در داده موجودند.</label><p class="field-hint">داده‌های منبع و روابط جدول‌ها پیش از محاسبه اعتبارسنجی می‌شوند.</p></details><details class="dashboard-metric-definitions"><summary>تعریف و وضعیت شاخص‌ها</summary>${report.metrics.map(metric => `<div class="metric-definition-row"><strong>${escapeHtml(metric.label)}<br><span>${metric.available ? "✓ قابل محاسبه" : "داده یا تعریف کافی نیست"}</span></strong><span>${escapeHtml(metric.description)}${metric.reason ? `<small>${escapeHtml(metric.reason)}</small>` : ""}</span></div>`).join("")}</details>${report.relationships.length ? `<details class="dashboard-metric-definitions"><summary>ارتباط معتبر منابع</summary>${report.relationships.map(relation => `<div class="metric-definition-row"><strong>${relation.dimension === "product" ? "محصولات" : "مشتریان"}</strong><span>${escapeHtml(report.datasets.find(dataset => dataset.id === relation.dimension_dataset_id)?.name || "")} · ${relation.cardinality === "many_to_one" ? "چند رکورد با یک مرجع یکتا" : "یک رکورد با یک مرجع یکتا"}</span></div>`).join("")}</details>` : ""}<button class="btn btn-primary" type="submit">ذخیره تنظیمات داشبورد</button><p id="dash-config-message" class="status-msg" role="status"></p></form>`;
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
  const message = document.getElementById("dash-config-message"); message.textContent = "در حال ذخیره…";
  try {
    await fetchJson(`${API_BASE}/metrics/config?${workspaceQuery()}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cfg) });
    if (generation !== workspaceGeneration) return;
    dashSettingsDirty = false; dashQuery = {}; dashSelected = null; dashDimension = null;
    await refreshDashboard(true);
    const updated = document.getElementById("dash-config-message"); if (updated) { updated.textContent = "تنظیمات ذخیره شد."; updated.className = "status-msg ok"; }
  } catch (error) { if (generation === workspaceGeneration) { message.textContent = error.message; message.className = "status-msg err"; } }
  finally { button.disabled = false; }
}

document.addEventListener("DOMContentLoaded", () => {
  dashboardRoot().addEventListener("click", event => {
    const target = event.target.closest("button");
    if (!target) return;
    const data = target.dataset;
    if (data.dashRetry !== undefined) refreshDashboard(true);
    if (data.toggleRange !== undefined) { dashRangeOpen = !dashRangeOpen; renderDashboard(); }
    if (data.dashMetric) { dashSelected = data.dashMetric; renderDashboard(); }
    if (data.chartType) { dashChartType = data.chartType; renderDashboard(); }
    if (data.dashDimension) { dashDimension = data.dashDimension; dashSearch = ""; dashSort = "desc"; renderDashboard(); }
    if (data.dashSort) { dashSort = data.dashSort; renderDashboard(); }
    if (data.rankIndex !== undefined) { const row = sortedRankRows()[Number(data.rankIndex)]; if (row) applyDimensionFilter(row.key); }
    if (data.clearFilter !== undefined) { delete dashQuery.dimension; delete dashQuery.value; refreshDashboard(true); }
    if (target.id === "dash-apply-range") {
      const start = latinDigits(document.getElementById("dash-start").value), end = latinDigits(document.getElementById("dash-end").value);
      delete dashQuery.preset;
      dashRangeOpen = false;
      dashQuery = { ...dashQuery, start, end, calendar: "jalali" }; refreshDashboard(true);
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
    if (event.target.id === "dash-compare") { dashComparison = event.target.checked; renderDashboard(); }
  });
  dashboardRoot().addEventListener("input", event => { if (event.target.id === "dash-search") { dashSearch = event.target.value; renderRankTable(); } });
  dashboardRoot().addEventListener("input", event => {
    if (event.target.id === "dash-start" || event.target.id === "dash-end") dashDraft[event.target.id] = event.target.value;
  });
  dashboardSettingsRoot().addEventListener("input", () => { dashSettingsDirty = true; });
  dashboardSettingsRoot().addEventListener("change", event => {
    dashSettingsDirty = true;
    if (event.target.name === "dataset_id") {
      const dataset = dashReport?.datasets.find(item => item.id === Number(event.target.value));
      const select = event.target.form.elements.operating_expense_column;
      const options = optionList([["", "انتخاب نشده"], ...(dataset?.columns || []).filter(column => ["INTEGER", "REAL"].includes(column.type)).map(column => [column.name, column.label])], "");
      select.innerHTML = options;
      event.target.form.elements.net_amount_column.innerHTML = options;
    }
  });
  dashboardSettingsRoot().addEventListener("submit", event => { if (event.target.id === "dashboard-config-form") { event.preventDefault(); saveDashboardSettings(event.target); } });
  document.addEventListener("visibilitychange", () => { if (document.hidden) clearTimeout(dashTimer); else if (workspaceId) pollDashboard(); });
});
