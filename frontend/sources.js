/* Bilingual source management and the six-step import wizard. */
const sourceTypes = { csv: t("فایل CSV"), excel: t("فایل اکسل"), sheets: "Google Sheets" };
const roleLabels = { transaction_date: t("تاریخ تراکنش"), invoice_id: t("شماره فاکتور"), revenue: t("درآمد / مبلغ فروش"), cost: t("هزینه"), product: t("محصول"), quantity: t("تعداد"), customer: t("مشتری"), branch: t("شعبه"), payment_method: t("روش پرداخت") };
const typeLabels = { numeric: isPersian ? "عدد" : "Number", text: t("متن"), categorical: t("دسته‌بندی"), identifier: t("شناسه"), boolean: t("بله / خیر"), date: t("تاریخ") };
const wizardSteps = [t("انتخاب منبع"), t("پیش‌نمایش"), t("تطبیق ستون‌ها"), t("بررسی کیفیت"), t("روش به‌روزرسانی"), t("تأیید نهایی")];
let sourceItems = [];
let wizard = null;

const sourceEl = id => document.getElementById(id);
const faNumber = value => Number(value || 0).toLocaleString(uiLocale);
const faDate = value => value ? new Intl.DateTimeFormat(isPersian ? "fa-IR-u-ca-persian" : "en-US", { timeZone: "Asia/Tehran", dateStyle: "medium", timeStyle: "short" }).format(new Date(value)) : "—";
const checked = value => value ? " checked" : "";
const selected = value => value ? " selected" : "";

function sourceApi(path = "", payload) {
  return fetchJson(`${API_BASE}/sources${path}?${workspaceQuery()}`, payload === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
}

function sourceMessage(message = "", error = false) {
  const status = sourceEl("source-status");
  status.textContent = message;
  status.className = `status-msg ${error ? "err" : message ? "ok" : ""}`;
}

function resetSources() {
  wizard = null;
  sourceItems = [];
  sourceEl("source-wizard").hidden = true;
  sourceEl("source-wizard").replaceChildren();
  sourceEl("source-overview").hidden = false;
  sourceEl("source-history").hidden = true;
  sourceEl("source-history").replaceChildren();
  sourceEl("sources-list").innerHTML = `<p class="empty-hint">${t("برای مشاهده منابع وارد محیط کسب‌وکار شوید.")}</p>`;
  sourceMessage();
}

function sourceState(item) {
  if (item.status === "disconnected") return [t("قطع شده"), "warning"];
  if (item.running) return [t("در حال به‌روزرسانی"), "warning"];
  if (item.last_error) return [t("نیازمند بررسی"), "error"];
  if (item.kind !== "sheets") return [t("واردشده"), "ready"];
  return [t("متصل"), "ready"];
}

function renderSources() {
  const list = sourceEl("sources-list");
  if (!sourceItems.length) {
    list.innerHTML = `<div class="source-empty"><div class="source-empty-icon" aria-hidden="true">▤</div><h2>${t("هنوز منبع داده‌ای اضافه نشده")}</h2><p>${t("فایل فروش، هزینه‌ها یا لینک گوگل شیت را وارد کنید تا تحلیلگر بتواند از آن استفاده کند.")}</p><button class="btn btn-primary" data-source-action="add">${t("افزودن اولین منبع")}</button></div>`;
    return;
  }
  list.innerHTML = sourceItems.map(item => {
    const [label, tone] = sourceState(item);
    const disconnected = item.status === "disconnected";
    const freshness = disconnected ? t("اتصال قطع شده") : item.freshness === "manual" ? t("آخرین ورود دستی") : item.freshness === "recent" ? t("طبق زمان‌بندی") : t("نیازمند به‌روزرسانی");
    return `<article class="source-entry">
      <div class="source-entry-head"><span class="source-kind-icon" aria-hidden="true">${item.kind === "sheets" ? "▦" : "▤"}</span><div class="source-identity"><h2 dir="auto">${escapeHtml(item.name)}</h2><p>${sourceTypes[item.kind] || t("فایل")}</p></div><span class="item-status ${tone}">${label}</span></div>
      <dl class="source-facts"><div><dt>${t("تعداد رکورد")}</dt><dd>${faNumber(item.row_count)}</dd></div><div><dt>${t("آخرین ورود موفق")}</dt><dd>${faDate(item.last_success_at)}</dd></div><div><dt>${t("به‌روزرسانی بعدی")}</dt><dd>${item.next_sync_at ? faDate(item.next_sync_at) : t("دستی")}</dd></div><div><dt>${t("تازگی اطلاعات")}</dt><dd>${freshness}</dd></div></dl>
      ${item.last_error ? `<p class="source-error" role="status">${escapeHtml(t(item.last_error))}</p>` : ""}
      <div class="source-actions"><button class="btn btn-ghost btn-sm" data-source-action="history" data-source-id="${item.id}">${t("تاریخچه و خطاها")}</button>${disconnected ? "" : `<button class="btn btn-primary btn-sm" data-source-action="update" data-source-id="${item.id}" ${item.running ? "disabled" : ""}>${item.kind === "sheets" ? t("همگام‌سازی") : t("بارگذاری نسخه جدید")}</button><button class="btn btn-ghost btn-sm" data-source-action="edit" data-source-id="${item.id}">${t("ویرایش تطبیق ستون‌ها")}</button>${item.kind === "sheets" && item.strategy === "incremental" ? `<button class="btn btn-ghost btn-sm" data-source-action="schedule" data-source-id="${item.id}">${t("زمان‌بندی")}</button>` : ""}<button class="source-disconnect" data-source-action="disconnect" data-source-id="${item.id}">${t("قطع اتصال")}</button>`}</div>
      <div id="schedule-${item.id}" class="source-schedule" hidden></div></article>`;
  }).join("");
}

async function loadSources() {
  if (!workspaceId) return;
  const generation = workspaceGeneration;
  try {
    const items = await sourceApi();
    if (generation !== workspaceGeneration) return;
    sourceItems = items;
    renderSources();
  } catch (error) {
    if (generation === workspaceGeneration) sourceMessage(error.message, true);
  }
}

function startWizard(item = null) {
  if (!workspaceId) return;
  wizard = {
    step: 0, item, kind: item?.kind === "sheets" ? "sheets" : "file", file: null, name: item?.name || "", link: item?.config?.spreadsheet_id || "", sheet: item?.config?.sheet || "", encoding: item?.config?.encoding || "", account: "", preview: null,
    options: { roles: { ...(item?.mapping?.roles || {}) }, required: [...(item?.mapping?.required || [])], currency: item?.mapping?.currency || "", calendar: item?.mapping?.calendar || "auto", date_order: item?.mapping?.date_order || "auto" }, keys: [...(item?.keys || [])], strategy: item?.strategy || "snapshot", interval: item?.interval_minutes ?? (item ? 0 : 1440), replace: false, confirmSnapshot: false, allowRejected: false, busy: false, error: "", result: null,
  };
  sourceMessage();
  sourceEl("source-overview").hidden = true;
  sourceEl("source-wizard").hidden = false;
  sourceEl("add-source").disabled = true;
  renderWizard();
  if (wizard.kind === "sheets") loadAccount();
}

function closeWizard() {
  wizard = null;
  sourceEl("source-wizard").hidden = true;
  sourceEl("source-wizard").replaceChildren();
  sourceEl("source-overview").hidden = false;
  sourceEl("add-source").disabled = !workspaceId;
}

async function loadAccount() {
  const current = wizard;
  try {
    const account = await sourceApi("/sheets/account");
    if (wizard === current) { current.account = account.email; current.error = ""; renderWizard(); }
  } catch (error) {
    if (wizard === current) { current.error = error.message; renderWizard(); }
  }
}

function renderStepOne(w) {
  return `<p class="wizard-intro">${t("فایل اطلاعات کسب‌وکار یا یک برگه گوگل شیت را انتخاب کنید.")}</p>
    <div class="source-choice"><label><input type="radio" name="source-kind" value="file" ${checked(w.kind === "file")} ${w.item ? "disabled" : ""}><span><strong>${t("بارگذاری فایل")}</strong><small>CSV، XLSX ${t("یا")} XLS</small></span></label><label><input type="radio" name="source-kind" value="sheets" ${checked(w.kind === "sheets")} ${w.item ? "disabled" : ""}><span><strong>${t("گوگل شیت")}</strong><small>${t("به‌روزرسانی خودکار")}</small></span></label></div>
    ${w.kind === "file" ? `<label class="wizard-file"><span>${t("فایل داده (حداکثر")} ${faNumber(sessionState?.max_upload_size_mb || 20)} ${t("مگابایت)")}</span><input id="wizard-file" class="visually-hidden" type="file" accept=".csv,.xlsx,.xls"><span class="file-picker-label">${t("انتخاب فایل")}</span><small dir="auto">${escapeHtml(w.file?.name || t("فایلی انتخاب نشده"))}</small></label><details><summary>${t("تنظیمات کدگذاری فایل")} CSV</summary><label>${t("کدگذاری")}<select id="wizard-encoding"><option value="">${t("تشخیص خودکار")}</option>${[["utf-8-sig", "UTF-8"], ["cp1256", t("Windows فارسی")], ["utf-16", "UTF-16"], ["windows-1252", t("Windows لاتین")]].map(([key, label]) => `<option value="${key}"${selected(w.encoding === key)}>${label}</option>`).join("")}</select></label></details>` : `<p class="source-note">${t("در")} Google Sheets ${t("گزینه")} Share ${t("را بزنید و این ایمیل را به عنوان")} Viewer (${t("مشاهده‌کننده) اضافه کنید.")}</p><div class="account-box" dir="ltr">${escapeHtml(w.account || "...")}</div><label>${t("لینک گوگل شیت")}<input id="wizard-link" type="text" dir="ltr" value="${escapeHtml(w.link)}" placeholder="https://docs.google.com/spreadsheets/d/…"></label>`}
    <label>${t("نام منبع")}<input id="wizard-name" maxlength="120" value="${escapeHtml(w.name)}" placeholder="${t("مثلاً فروش ماهانه")}"></label>`;
}

function dataPreviewTable(preview) {
  return `<div class="table-wrap wizard-table"><table class="data-table"><thead><tr>${preview.columns.map(col => `<th scope="col" dir="auto">${escapeHtml(col.original_name || col.name)}<small>${typeLabels[col.semantic_type] || t("متن")}</small></th>`).join("")}</tr></thead><tbody>${preview.rows.map(row => `<tr>${row.map(value => `<td dir="auto">${escapeHtml(value ?? "—")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function renderStepTwo(w) {
  return `<p class="wizard-intro">${faNumber(w.preview.row_count)} ${t("سطر و")} ${faNumber(w.preview.columns.length)} ${t("ستون پیدا شد. چند سطر نخست را بررسی کنید.")}</p>${w.preview.sheets.length ? `<label>${t("برگه موردنظر")}<select id="wizard-sheet">${w.preview.sheets.map(sheet => `<option value="${escapeHtml(sheet)}"${selected(sheet === w.preview.sheet)}>${escapeHtml(sheet)}</option>`).join("")}</select></label>` : ""}${dataPreviewTable(w.preview)}`;
}

function renderStepThree(w) {
  return `<p class="wizard-intro">${t("معنی ستون‌ها را بررسی کنید. برای اطلاعاتی که در فایل شما وجود ندارد، انتخابی لازم نیست.")}</p><button class="btn btn-ghost btn-sm" data-wizard-action="suggest">${t("پیشنهاد هوشمند ستون‌های نامشخص")}</button><p class="field-hint">${t("در این حالت فقط نام ستون‌ها برای پیشنهاد به")} Gemini ${t("فرستاده می‌شود.")}</p>
    <div class="table-wrap wizard-table"><table class="data-table mapping-table"><thead><tr><th>${t("عنوان ستون")}</th><th>${t("معنی ستون")}</th><th>${t("شناسه یکتا")}</th><th>${t("ضروری")}</th></tr></thead><tbody>${w.preview.columns.map((col, index) => `<tr><td dir="auto">${escapeHtml(col.original_name || col.name)}<small>${typeLabels[col.semantic_type] || t("متن")}</small></td><td data-label="${t("معنی ستون")}"><select data-map="${index}" aria-label="${t("معنی")} ${escapeHtml(col.original_name || col.name)}"><option value="">${t("بدون تطبیق")}</option>${Object.entries(roleLabels).map(([value, label]) => `<option value="${value}"${selected(w.options.roles[col.name] === value)}>${label}</option>`).join("")}</select></td><td data-label="${t("شناسه یکتا")}"><input type="checkbox" data-key="${index}" aria-label="${t("شناسه")} ${escapeHtml(col.original_name || col.name)}"${checked(w.keys.includes(col.name))}></td><td data-label="${t("ضروری")}"><input type="checkbox" data-required="${index}" aria-label="${t("ضروری")} ${escapeHtml(col.original_name || col.name)}"${checked(w.options.required.includes(col.name))}></td></tr>`).join("")}</tbody></table></div><p class="field-hint">${t("شناسه یکتا مشخص می‌کند کدام سطر مربوط به یک رکورد قبلی است. در صورت نیاز چند ستون را با هم انتخاب کنید.")}</p>
    <div class="wizard-fields"><label>${t("واحد مبلغ")}<select id="wizard-currency"><option value="">${t("انتخاب کنید")}</option><option value="rial"${selected(w.options.currency === "rial")}>${t("ریال")}</option><option value="toman"${selected(w.options.currency === "toman")}>${t("تومان")}</option><option value="unspecified"${selected(w.options.currency === "unspecified")}>${t("واحد دیگری / نامشخص")}</option></select><small>${t("ریال و تومان در پایگاه داده به ریال ذخیره می‌شوند.")}</small></label><label>${t("نوع تاریخ")}<select id="wizard-calendar"><option value="auto">${t("تشخیص سال")}</option><option value="jalali"${selected(w.options.calendar === "jalali")}>${t("شمسی")}</option><option value="gregorian"${selected(w.options.calendar === "gregorian")}>${t("میلادی")}</option></select></label><label>${t("ترتیب روز و ماه")}<select id="wizard-date-order"><option value="auto">${t("سال در ابتدا یا تشخیص خودکار")}</option><option value="dmy"${selected(w.options.date_order === "dmy")}>${t("روز / ماه / سال")}</option><option value="mdy"${selected(w.options.date_order === "mdy")}>${t("ماه / روز / سال")}</option></select></label></div>`;
}

function qualityErrors(errors) {
  if (!errors?.length) return "";
  return `<div class="table-wrap wizard-table"><table class="data-table"><thead><tr><th>${t("سطر داده")}</th><th>${t("ستون")}</th><th>${t("توضیح")}</th></tr></thead><tbody>${errors.map(issue => `<tr><td>${faNumber(issue.row)}</td><td dir="auto">${escapeHtml(issue.column)}</td><td>${escapeHtml(t(issue.message))}</td></tr>`).join("")}</tbody></table></div>${errors.length >= 200 ? `<p class="field-hint">${t("حداکثر ۲۰۰ خطا و هشدار نخست نمایش داده می‌شود.")}</p>` : ""}`;
}

function countGrid(values) {
  return `<dl class="source-counts">${values.map(([label, value]) => `<div><dt>${label}</dt><dd>${faNumber(value)}</dd></div>`).join("")}</dl>`;
}

function renderStepFour(w) {
  const v = w.validation;
  return `<p class="wizard-intro">${t("نتیجه بررسی اطلاعات به صورت زیر است. در صورت وجود خطا می‌توانید به مرحله قبل برگردید یا فایل را اصلاح کنید.")}</p>${countGrid([[t("رکورد معتبر"), v.valid], [t("تکراری"), v.skipped], [t("نامعتبر"), v.rejected], [t("تکراری احتمالی"), v.possible_duplicates]])}${v.schema_message ? `<p class="source-error">${escapeHtml(t(v.schema_message))}</p>` : ""}${qualityErrors(v.errors)}${v.conflicting_keys ? `<p class="source-error">${t("شناسه‌های تکراری با مقادیر متفاوت را اصلاح کنید.")}</p>` : v.rejected ? `<label class="wizard-check"><input type="checkbox" id="wizard-allow-rejected"${checked(w.allowRejected)}> ${t("فقط سطرهای معتبر را وارد کن. سطرهای نامعتبر گزارش می‌شوند.")}</label>` : `<p class="source-note">${t("بررسی داده‌ها انجام شد.")}</p>`}`;
}

function renderStepFive(w) {
  return `<p class="wizard-intro">${t("انتخاب کنید داده‌ها در ورود‌های بعدی چگونه به‌روز شوند.")}</p><label>${t("روش به‌روزرسانی")}<select id="wizard-strategy"><option value="snapshot"${selected(w.strategy === "snapshot")}>${t("ورود دستی بدون شناسه یکتا")}</option><option value="incremental"${selected(w.strategy === "incremental")} ${w.keys.length ? "" : "disabled"}>${t("افزودن و به‌روزرسانی با شناسه یکتا")}</option></select></label>
    ${w.strategy === "snapshot" ? `<label class="wizard-check"><input type="checkbox" id="wizard-snapshot"${checked(w.confirmSnapshot)}> ${t("تأیید می‌کنم داده بدون شناسه یکتا وارد شود. برای تغییر آن بعداً باید شناسه انتخاب کنم یا جایگزینی را تأیید کنم.")}</label>` : `<p class="source-note">${t("سطرهای جدید اضافه و سطرهای تغییر یافته با همان شناسه به‌روزرسانی می‌شوند. سطرهای قبلی حذف نمی‌شوند.")}</p>`}
    ${w.item ? `<details ${w.validation?.schema_message ? "open" : ""}><summary>${t("جایگزینی کامل (تنظیم پیشرفته)")}</summary><label class="wizard-check"><input type="checkbox" id="wizard-replace"${checked(w.replace)}> ${t("تأیید می‌کنم تمام داده‌های قبلی این منبع با فایل یا برگه فعلی جایگزین شود.")}</label><p class="field-hint">${t("اگر داده جدید نامعتبر باشد، جایگزینی انجام نمی‌شود.")}</p></details>` : ""}
    ${w.kind === "sheets" && w.strategy === "incremental" ? `<label>${t("زمان‌بندی")}<select id="wizard-interval">${scheduleOptions(w.interval)}</select></label><p class="field-hint">${t("زمان‌بندی به صورت دوره‌ای و با آخرین داده خوانده‌شده انجام می‌شود.")}</p>` : `<p class='field-hint'>${t("برای به‌روزرسانی دستی فایل جدید را از صفحه منابع داده انتخاب کنید.")}</p>`}`;
}

function scheduleOptions(value) {
  const intervals = [[0, t("فقط دستی")], [15, t("هر ۱۵ دقیقه")], [60, t("هر ساعت")], [360, t("هر ۶ ساعت")], [1440, t("روزانه")], [10080, t("هفتگی")]];
  if (!intervals.some(([minutes]) => minutes === value)) intervals.push([value, `${t("هر")} ${faNumber(value)} ${t("دقیقه")}`]);
  return intervals.map(([minutes, label]) => `<option value="${minutes}"${selected(minutes === value)}>${label}</option>`).join("");
}

function renderStepSix(w) {
  if (w.result) return `<div class="source-completion"><h2>${t("ورود داده انجام شد")}</h2>${countGrid([[t("جدید"), w.result.inserted], [t("به‌روز شده"), w.result.updated], [t("رد شده به دلیل تکرار"), w.result.skipped], [t("نامعتبر"), w.result.rejected], [t("جایگزین شده"), w.result.removed], [t("کل رکوردها"), w.result.row_count]])}<p>${t("نتیجه در تاریخچه منبع ثبت شده است.")}</p></div>`;
  return `<p class="wizard-intro">${t("تنظیمات را بررسی و ورود داده را تأیید کنید.")}</p><dl class="confirmation-list"><div><dt>${t("منبع")}</dt><dd dir="auto">${escapeHtml(w.name)}</dd></div><div><dt>${t("رکوردهای معتبر")}</dt><dd>${faNumber(w.validation.valid)}</dd></div><div><dt>${t("روش به‌روزرسانی")}</dt><dd>${w.replace ? t("جایگزینی کامل") : w.strategy === "incremental" ? t("افزایشی") : t("دستی")}</dd></div><div><dt>${t("شناسه یکتا")}</dt><dd dir="auto">${escapeHtml(w.keys.join("، ") || t("انتخاب نشده"))}</dd></div></dl><p class="source-note">${t("پس از ثبت، تعداد سطرهای جدید، به‌روز شده، تکراری و نامعتبر نمایش داده می‌شود.")}</p>`;
}

function renderWizard() {
  const w = wizard;
  if (!w) return;
  const content = [renderStepOne, renderStepTwo, renderStepThree, renderStepFour, renderStepFive, renderStepSix][w.step](w);
  sourceEl("source-wizard").innerHTML = `<div class="wizard-header"><div><h2 id="wizard-title">${w.item ? t("به‌روزرسانی منبع") : t("افزودن منبع داده")}</h2><p>${t("مرحله")} ${faNumber(w.step + 1)} ${t("از ۶")}</p></div><button class="btn btn-ghost btn-sm" data-wizard-action="close" ${w.busy ? "disabled" : ""}>${w.result ? t("بستن") : t("انصراف")}</button></div><ol class="wizard-steps">${wizardSteps.map((label, index) => `<li class="${index === w.step ? "active" : index < w.step ? "done" : ""}" ${index === w.step ? 'aria-current="step"' : ""}><span>${index < w.step ? "✓" : faNumber(index + 1)}</span>${label}</li>`).join("")}</ol><div class="wizard-body"><h3>${wizardSteps[w.step]}</h3>${content}${w.error ? `<p class="source-error" role="alert">${escapeHtml(t(w.error))}</p>` : ""}${w.busy ? `<p role="status" class="field-hint">${t("در حال پردازش، لطفاً صبر کنید…")}</p>` : ""}</div><div class="wizard-footer"><button class="btn btn-ghost" data-wizard-action="back" ${w.step === 0 || w.busy || w.result ? "disabled" : ""}>${t("مرحله قبل")}</button><button class="btn btn-primary" data-wizard-action="next" ${w.busy ? "disabled" : ""}>${w.result ? t("بازگشت به منابع") : w.step === 5 ? t("ثبت و ورود داده") : t("ادامه")}</button></div>`;
  if (w.busy) sourceEl("source-wizard").querySelectorAll("input,select,button").forEach(control => { control.disabled = true; });
}

function payload(w) {
  return { session_id: w.preview.session_id, options: { ...w.options, currency: w.options.currency || null }, keys: w.keys };
}

async function previewWizard(w) {
  if (w.kind === "file") {
    if (!w.file) throw new Error(t("یک فایل انتخاب کنید."));
    const form = new FormData();
    form.append("file", w.file); form.append("workspace_id", workspaceId);
    if (w.sheet) form.append("sheet", w.sheet);
    if (w.encoding) form.append("encoding", w.encoding);
    if (w.item) form.append("source_id", w.item.id);
    w.preview = await fetchJson(`${API_BASE}/sources/preview/file`, { method: "POST", body: form });
  } else {
    if (!w.link) throw new Error(t("لینک گوگل شیت را وارد کنید."));
    w.preview = await sourceApi("/preview/sheets", { link: w.link, sheet: w.sheet || null, source_id: w.item?.id || null });
  }
  w.sheet = w.preview.sheet || "";
  const names = new Set(w.preview.columns.map(col => col.name));
  const savedColumns = new Set(w.item && Object.hasOwn(w.item.mapping || {}, "roles") ? w.item.columns.map(col => col.name) : []);
  const suggestions = Object.fromEntries(Object.entries(w.preview.mapping).filter(([key]) => !savedColumns.has(key)));
  w.options.roles = Object.fromEntries(Object.entries({ ...suggestions, ...w.options.roles }).filter(([key]) => names.has(key)));
  w.keys = w.keys.filter(key => names.has(key));
  w.options.required = w.options.required.filter(key => names.has(key));
  if (!w.name.trim()) w.name = w.file?.name.replace(/\.[^.]+$/, "").slice(0, 120) || w.sheet || t("گوگل شیت");
}

async function wizardWork(task) {
  const current = wizard;
  if (!current || current.busy) return;
  current.busy = true; current.error = ""; renderWizard();
  try { await task(current); }
  catch (error) { if (wizard === current) current.error = error.message; }
  finally { if (wizard === current) { current.busy = false; renderWizard(); } }
}

async function wizardNext(w) {
  if (w.result) { closeWizard(); await loadSources(); await loadDatasets(); return; }
  if (w.step === 0) await previewWizard(w);
  if (w.step === 2) {
    w.validation = await sourceApi("/validate", payload(w));
    w.strategy = w.keys.length ? "incremental" : "snapshot";
    w.allowRejected = false;
  }
  if (w.step === 3 && w.validation.rejected && !w.allowRejected) throw new Error(t("خطاهای فایل را اصلاح کنید یا ورود سطرهای معتبر را تأیید کنید."));
  if (w.step === 4) {
    if (w.strategy === "snapshot" && !w.confirmSnapshot) throw new Error(t("ورود بدون شناسه یکتا را تأیید کنید."));
    if (w.validation.schema_message && !w.replace) throw new Error(t(w.validation.schema_message));
    if (w.replace && w.validation.rejected) throw new Error(t("برای جایگزینی کامل ابتدا خطاها را اصلاح کنید."));
    if (w.strategy === "incremental" && !w.keys.length) throw new Error(t("شناسه یکتا را در مرحله تطبیق انتخاب کنید."));
  }
  if (w.step === 5) {
    w.result = await sourceApi("/commit", { ...payload(w), name: w.name.trim(), strategy: w.strategy, confirm_snapshot: w.confirmSnapshot, confirm_replace: w.replace, allow_rejected: w.allowRejected, interval_minutes: w.kind === "sheets" && w.strategy === "incremental" ? w.interval : 0 });
    if (wizard === w) { await loadDatasets(); await loadSources(); refreshDashboard(true); }
    return;
  }
  if (wizard === w) w.step++;
}

async function showHistory(item) {
  const generation = workspaceGeneration;
  const records = await sourceApi(`/${item.id}/history`);
  if (generation !== workspaceGeneration) return;
  const panel = sourceEl("source-history"); panel.hidden = false;
  panel.innerHTML = `<div class="wizard-header"><h2>${t("تاریخچه")} ${escapeHtml(item.name)}</h2><button class="btn btn-ghost btn-sm" data-source-action="close-history">${t("بستن")}</button></div>${records.length ? records.map(run => `<details class="sync-history-run"><summary>${faDate(run.finished_at || run.started_at)} — ${run.status === "success" ? t("موفق") : run.status === "failed" ? t("ناموفق") : t("در حال اجرا")}</summary>${countGrid([[t("جدید"), run.inserted], [t("به‌روز شده"), run.updated], [t("تکراری"), run.skipped], [t("نامعتبر"), run.rejected], [t("حذف در جایگزینی"), run.removed]])}${run.error ? `<p class="source-error">${escapeHtml(t(run.error))}</p>` : ""}${qualityErrors(run.errors)}</details>`).join("") : `<p>${t("تاریخچه‌ای ثبت نشده است.")}</p>`}`;
  panel.scrollIntoView({ block: "nearest" });
}

async function handleSourceAction(event) {
  const button = event.target.closest("[data-source-action]");
  if (!button || !workspaceId) return;
  const action = button.dataset.sourceAction;
  if (action === "add") { startWizard(); return; }
  if (action === "close-history") { sourceEl("source-history").hidden = true; return; }
  const item = sourceItems.find(source => source.id === Number(button.dataset.sourceId));
  if (!item) return;
  const generation = workspaceGeneration;
  if (action === "edit" || action === "update" && (item.kind !== "sheets" || item.strategy !== "incremental")) { startWizard(item); return; }
  if (action === "schedule") {
    const panel = sourceEl(`schedule-${item.id}`); panel.hidden = !panel.hidden;
    panel.innerHTML = `<label>${t("زمان‌بندی ورود داده")}<select>${scheduleOptions(item.interval_minutes)}</select></label><button class="btn btn-primary btn-sm" data-source-action="save-schedule" data-source-id="${item.id}">${t("ذخیره زمان‌بندی")}</button>`; return;
  }
  if (action === "disconnect" && !window.confirm(t("اتصال منبع قطع شود؟ اطلاعات واردشده قبلی حفظ می‌شود."))) return;
  button.disabled = true; sourceMessage(t("در حال انجام درخواست…"));
  try {
    if (action === "history") { await showHistory(item); if (generation === workspaceGeneration) sourceMessage(); return; }
    if (action === "update") {
      const result = await sourceApi(`/${item.id}/sync`, {});
      if (generation === workspaceGeneration) sourceMessage(`${faNumber(result.inserted)} ${t("رکورد جدید،")} ${faNumber(result.updated)} ${t("به‌روز شده،")} ${faNumber(result.skipped)} ${t("تکراری")}`);
    } else if (action === "disconnect") {
      await sourceApi(`/${item.id}/disconnect`, {});
      if (generation === workspaceGeneration) sourceMessage(t("اتصال منبع قطع شد. داده‌های قبلی حفظ شده‌اند."));
    } else if (action === "save-schedule") {
      await sourceApi(`/${item.id}/schedule`, { interval_minutes: Number(sourceEl(`schedule-${item.id}`).querySelector("select").value) });
      if (generation === workspaceGeneration) sourceMessage(t("زمان‌بندی ذخیره شد."));
    }
    if (generation === workspaceGeneration) { await loadSources(); await loadDatasets(); refreshDashboard(true); }
  } catch (error) {
    if (generation === workspaceGeneration) { sourceMessage(error.message, true); await loadSources(); }
  } finally { button.disabled = false; }
}

document.addEventListener("DOMContentLoaded", () => {
  sourceEl("add-source").addEventListener("click", () => startWizard());
  sourceEl("source-overview").addEventListener("click", handleSourceAction);
  sourceEl("source-wizard").addEventListener("input", event => {
    if (!wizard || wizard.busy) return;
    if (event.target.id === "wizard-name") wizard.name = event.target.value;
    if (event.target.id === "wizard-link") wizard.link = event.target.value;
  });
  sourceEl("source-wizard").addEventListener("change", event => {
    const w = wizard, target = event.target;
    if (!w || w.busy) return;
    if (target.name === "source-kind") { w.kind = target.value; w.sheet = ""; w.preview = null; w.error = ""; renderWizard(); if (w.kind === "sheets") loadAccount(); }
    if (target.id === "wizard-file") { w.file = target.files[0] || null; w.sheet = ""; if (!w.item && w.file) w.name = w.file.name.replace(/\.[^.]+$/, ""); renderWizard(); }
    if (target.id === "wizard-encoding") w.encoding = target.value;
    if (target.id === "wizard-sheet") { w.sheet = target.value; wizardWork(previewWizard); }
    if (target.dataset.map !== undefined) { const name = w.preview.columns[Number(target.dataset.map)].name; if (target.value) w.options.roles[name] = target.value; else delete w.options.roles[name]; }
    for (const [attribute, field] of [["key", "keys"], ["required", "required"]]) {
      if (target.dataset[attribute] !== undefined) {
        const name = w.preview.columns[Number(target.dataset[attribute])].name;
        const values = attribute === "key" ? w.keys : w.options.required;
        const next = target.checked ? [...values, name] : values.filter(value => value !== name);
        if (attribute === "key") w.keys = next; else w.options.required = next;
      }
    }
    if (target.id === "wizard-currency") w.options.currency = target.value;
    if (target.id === "wizard-calendar") w.options.calendar = target.value;
    if (target.id === "wizard-date-order") w.options.date_order = target.value;
    if (target.id === "wizard-allow-rejected") w.allowRejected = target.checked;
    if (target.id === "wizard-strategy") { w.strategy = target.value; renderWizard(); }
    if (target.id === "wizard-snapshot") w.confirmSnapshot = target.checked;
    if (target.id === "wizard-replace") w.replace = target.checked;
    if (target.id === "wizard-interval") w.interval = Number(target.value);
  });
  sourceEl("source-wizard").addEventListener("click", event => {
    const action = event.target.closest("[data-wizard-action]")?.dataset.wizardAction;
    if (!wizard || wizard.busy || !action) return;
    if (action === "close") { closeWizard(); return; }
    if (action === "back") { wizard.step = Math.max(0, wizard.step - 1); wizard.error = ""; renderWizard(); return; }
    if (action === "next") wizardWork(wizardNext);
    if (action === "suggest") wizardWork(async w => { const result = await sourceApi("/suggest", payload(w)); w.options.roles = { ...result.mapping, ...w.options.roles }; });
  });
});
