import {request, uploadForm} from "./api.js";
const $ = id => document.getElementById(id);
let selectedFile = null;
let submitting = false;
let loadVersion = 0;
let optionsVersion = 0;
let currentUploadId = null;
let currentBatchId = null;
let pollTimer = null;
let allAnalysisResults = [];
let brands = [];
let llmConfigured = false;
const BAD_CASE_TYPES = ["意向判断错误", "有效性判断错误", "流程错误", "知识错误", "其他"];
const INTENT_LEVEL_OPTIONS = ["高意向", "有意向", "意向待定", "无意向"];
let currentBadcases = new Map(); // row_number -> {error_type, correct_intent_level, reason}
function pad(number, width = 3) { return String(number).padStart(width, "0"); }
function localTime(raw) {
  const date = new Date(raw.replace(" ", "T") + "Z");
  return Number.isNaN(date.getTime()) ? raw : date.toLocaleString("zh-CN", {hour12:false});
}
function td(text, className) {
  const cell = document.createElement("td");
  if (className) cell.className = className;
  cell.textContent = text;
  return cell;
}
function notify(message, error = false) {
  const node = $("upload-error");
  node.textContent = message;
  node.classList.toggle("error", error);
}
function renderResults(detail) {
  const body = $("results-body");
  body.replaceChildren();
  $("results-title").textContent = "解析结果 · " + detail.file_name;
  $("results-count").textContent = "共 " + detail.row_count + " 条通话记录 · 上传于 " + localTime(detail.created_time);
  const width = Math.max(3, String(detail.row_count).length);
  for (const row of detail.rows) {
    const tr = document.createElement("tr");
    tr.append(td(pad(row.row_number, width), "col-index"), td(row.content, "col-content"));
    body.append(tr);
  }
  $("results-panel").hidden = false;
  currentUploadId = detail.id;
  $("analysis-panel").hidden = false;
  resetAnalysisState();
}
function updateSubmitState() {
  $("upload-submit").disabled = !selectedFile || submitting;
}
function pickFile(file) {
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".xlsx")) {
    notify("仅支持 .xlsx 格式的文件。", true);
    return;
  }
  selectedFile = file;
  $("upload-name").textContent = file.name;
  $("upload-meta").hidden = false;
  $("upload-clear").hidden = false;
  notify("");
  updateSubmitState();
}
async function submitUpload() {
  if (!selectedFile || submitting) return;
  submitting = true;
  updateSubmitState();
  $("upload-submit").textContent = "正在上传解析…";
  notify("");
  try {
    const formData = new FormData();
    formData.append("file", selectedFile, selectedFile.name);
    await uploadForm("/uploads", formData);
    renderResults(await request("/uploads/latest"));
    await loadAnalysisOptions();
  } catch (error) { notify(error.message, true); }
  finally {
    submitting = false;
    $("upload-submit").textContent = "上传并解析";
    updateSubmitState();
  }
}
// ---------------- AI analysis ----------------
function stopPolling() {
  if (pollTimer !== null) { clearInterval(pollTimer); pollTimer = null; }
}
function resetAnalysisState() {
  stopPolling();
  currentBatchId = null;
  allAnalysisResults = [];
  $("analysis-results-wrap").hidden = true;
  $("analysis-results-body").replaceChildren();
  $("analysis-progress").hidden = true;
  $("analysis-batch-info").hidden = true;
  $("analysis-mismatch-summary").hidden = true;
  $("analysis-error").textContent = "";
  $("analysis-export").hidden = true;
  $("analysis-retry").hidden = true;
  $("analysis-retry").disabled = false;
  $("analysis-retry").textContent = "重新分析失败记录";
  $("analysis-filters").hidden = true;
  $("filter-status").value = "";
  $("filter-validity").value = "";
  $("filter-intent").replaceChildren(new Option("全部", ""));
  resetAsrState();
  updateStartState();
}
function updatePromptInfo() {
  const brand = $("analysis-brand").value;
  const info = $("analysis-prompt-info");
  if (!brand) { info.textContent = ""; return; }
  const item = brands.find(option => option.brand === brand);
  if (!item) { info.textContent = "该品牌暂无质检标准"; return; }
  if (!item.prompt_ready) {
    info.textContent = item.prompt_name
      ? "该品牌 Prompt「" + item.prompt_name + " " + item.prompt_version + "」已停用"
      : "该品牌未配置 Prompt，请先在「Prompt 管理」中创建并启用";
    return;
  }
  info.textContent = "当前Prompt： " + item.prompt_name + " " + item.prompt_version;
}
function updateStartState() {
  const brand = $("analysis-brand").value;
  const item = brands.find(option => option.brand === brand);
  const ready = Boolean(brand && item?.prompt_ready && llmConfigured && currentUploadId !== null);
  $("analysis-start").disabled = !ready || pollTimer !== null || submitting;
}
function showBatchHeader(batch) {
  const info = $("analysis-batch-info");
  info.textContent = "品牌 " + batch.brand + " · Prompt " + batch.prompt_version
    + " · 共 " + batch.total_count + " 条 · 分析于 " + localTime(batch.created_time);
  info.hidden = false;
}
function showProgress(batch) {
  const done = batch.success_count + batch.error_count;
  const percent = batch.total_count ? Math.round(done / batch.total_count * 100) : 0;
  $("analysis-progress-fill").style.width = percent + "%";
  $("analysis-progress-text").textContent =
    "已分析 " + done + " / " + batch.total_count + " · 成功 " + batch.success_count + " · 失败 " + batch.error_count;
  $("analysis-progress").hidden = false;
}
function startPolling() {
  stopPolling();
  pollTimer = setInterval(async () => {
    try {
      const batch = await request("/analyses/" + currentBatchId);
      showProgress(batch);
      if (batch.status === "done") {
        stopPolling();
        await renderAnalysisResults(batch);
        startAsrPolling();
      }
    } catch { /* transient failure; keep polling */ }
  }, 1500);
}
function analysisColumns(brand) {
  // 列由后端品牌配置（export_fields）驱动：各品牌按自身配置决定是否输出有效性两列。
  const item = brands.find(option => option.brand === brand);
  const config = item?.export_fields || [];
  const want = key => config.length === 0 || config.includes(key);
  const columns = [
    { key: "lead_id", cls: "col-lead", label: "线索ID", get: row => row.lead_id || "—" },
    { key: "phone", cls: "col-phone", label: "客户手机号", get: row => row.phone || "—" },
    { key: "original_intent_level", cls: "col-original", label: "原意向等级", get: row => row.original_intent_level || "空" },
  ];
  if (want("validity")) columns.push({ key: "validity", cls: "col-validity", label: "有效性", get: row => row.validity || "—" });
  if (want("validity_reason")) columns.push({ key: "validity_reason", cls: "col-reason", label: "有效性原因", get: row => row.validity_reason || "—" });
  if (want("intent_level")) columns.push({ key: "intent_level", cls: "col-level", label: "AI意向等级", get: row => row.intent_level || "—" });
  if (want("intent_reason")) columns.push({ key: "intent_reason", cls: "col-reason", label: "意向判断依据", get: row => row.intent_reason || "—" });
  return columns;
}

function renderAnalysisHead(brand) {
  const head = $("analysis-results-head");
  const cols = $("analysis-results-cols");
  const columns = analysisColumns(brand);
  const widths = { "col-lead": "150px", "col-phone": "125px", "col-original": "105px", "col-validity": "85px", "col-level": "95px", "col-status": "90px" };
  cols.replaceChildren();
  for (const col of columns) {
    const c = document.createElement("col");
    c.className = col.cls;
    if (widths[col.cls]) c.style.width = widths[col.cls];
    cols.append(c);
  }
  const tr = document.createElement("tr");
  for (const col of columns) {
    const th = document.createElement("th");
    th.className = col.cls;
    th.textContent = col.label;
    tr.append(th);
  }
  const status = document.createElement("th");
  status.className = "col-status";
  status.textContent = "状态";
  tr.append(status);
  const badcase = document.createElement("th");
  badcase.className = "col-badcase";
  badcase.textContent = "Badcase";
  tr.append(badcase);
  head.replaceChildren(tr);
}

async function renderAnalysisResults(batch) {
  const results = await request("/analyses/" + batch.id + "/results?only_mismatch=true");
  allAnalysisResults = results;
  await refreshBadcases(batch.id);
  const body = $("analysis-results-body");
  body.replaceChildren();
  const summary = $("analysis-mismatch-summary");
  showBatchHeader(batch);
  const exportButton = $("analysis-export");
  const retryButton = $("analysis-retry");
  exportButton.hidden = false;
  retryButton.hidden = (batch.error_count || 0) === 0;
  $("analysis-filters").hidden = results.length === 0;
  fillFilterOptions(results);
  if (results.length === 0) {
    summary.textContent = "复核结果：该批次未发现与原判断不一致的记录，全部通过复核。";
    summary.hidden = false;
    $("analysis-results-wrap").hidden = true;
    renderBadcaseSummary(batch.id);
    updateStartState();
    return;
  }
  summary.textContent = "复核结果：共 " + results.length + " 条需要复核（AI 判定与原意向等级不一致；原判断为空及涉及「无意向」的记录不参与复核）。";
  summary.hidden = false;
  $("analysis-results-wrap").hidden = false;
  const columns = analysisColumns(batch.brand);
  renderAnalysisHead(batch.brand);
  const filtered = filterResults(results);
  for (const row of filtered) {
    body.append(buildResultRow(row, columns));
  }
  renderBadcaseSummary(batch.id);
  updateStartState();
}

function buildResultRow(row, columns) {
  const tr = document.createElement("tr");
  for (const col of columns) {
    const value = col.get(row);
    const cls = col.key === "original_intent_level" && !row.original_intent_level ? col.cls + " tag-empty" : col.cls;
    tr.append(td(value, cls));
  }
  if (row.status === "success") {
    tr.append(td("成功", "status-ok"));
  } else {
    tr.append(td("失败：" + row.error_message, "status-err"));
  }
  tr.append(buildBadcaseCell(row));
  return tr;
}

function buildBadcaseCell(row) {
  const cell = document.createElement("td");
  cell.className = "col-badcase";
  const existing = currentBadcases.get(row.row_number);
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "button small " + (existing ? "badcase-tagged" : "secondary");
  btn.textContent = existing ? "已标记·" + existing.error_type : "标记有误";
  btn.title = existing ? "点击查看/修改，或取消标记" : "人工确认 AI 判断有误，标记为 Badcase";
  btn.addEventListener("click", () => openBadcaseDialog(row));
  cell.append(btn);
  return cell;
}

async function refreshBadcases(batchId) {
  try {
    const items = await request("/analyses/" + batchId + "/badcases");
    currentBadcases = new Map(items.map(item => [item.row_number, item]));
  } catch {
    currentBadcases = new Map();
  }
}

function renderBadcaseSummary(batchId) {
  let bar = $("analysis-badcase-bar");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "analysis-badcase-bar";
    bar.className = "analysis-badcase-bar";
    const summary = $("analysis-mismatch-summary");
    summary.after(bar);
  }
  const total = currentBadcases.size;
  if (total === 0) { bar.hidden = true; bar.replaceChildren(); return; }
  const counts = BAD_CASE_TYPES
    .map(type => {
      const n = [...currentBadcases.values()].filter(item => item.error_type === type).length;
      return n > 0 ? type + " " + n : "";
    })
    .filter(Boolean)
    .join(" · ");
  bar.hidden = false;
  bar.replaceChildren();
  const text = document.createElement("span");
  text.textContent = "已标记 " + total + " 条 Badcase：" + counts;
  bar.append(text);
  const exportBtn = document.createElement("button");
  exportBtn.type = "button";
  exportBtn.className = "button secondary small";
  exportBtn.textContent = "导出Badcase";
  exportBtn.addEventListener("click", exportBadcases);
  bar.append(exportBtn);
}

function openBadcaseDialog(row) {
  let dialog = $("badcase-dialog");
  if (!dialog) {
    dialog = createBadcaseDialog();
    document.body.append(dialog);
  }
  dialog._row = row;
  const existing = currentBadcases.get(row.row_number);
  $("badcase-title").textContent = "标记 Badcase · 第 " + row.row_number + " 行" + (row.phone ? " · " + row.phone : "");
  $("badcase-ai").textContent = "AI 判定：" + (row.intent_level || "—") + "（原判：" + (row.original_intent_level || "空") + "）";
  $("badcase-type").value = existing?.error_type || "意向判断错误";
  $("badcase-correct").value = existing?.correct_intent_level || "";
  $("badcase-reason").value = existing?.reason || "";
  $("badcase-error").textContent = "";
  $("badcase-unmark").hidden = !existing;
  dialog.showModal();
}

function createBadcaseDialog() {
  const dialog = document.createElement("dialog");
  dialog.id = "badcase-dialog";
  dialog.className = "rule-dialog";
  dialog.innerHTML = `
    <form id="badcase-form">
      <header class="dialog-header"><p class="eyebrow">人工复核结论</p><h2 id="badcase-title">标记 Badcase</h2><p id="badcase-ai"></p></header>
      <fieldset>
        <div class="form-field"><label for="badcase-type">错误类型 <span aria-hidden="true">*</span></label>
          <select id="badcase-type">${BAD_CASE_TYPES.map(t => `<option value="${t}">${t}</option>`).join("")}</select>
          <small>选择你认为 AI 在哪类判断上出了错。</small></div>
        <div class="form-field"><label for="badcase-correct">人工正确值 <span class="optional">选填</span></label>
          <select id="badcase-correct"><option value="">（不填写）</option>${INTENT_LEVEL_OPTIONS.map(t => `<option value="${t}">${t}</option>`).join("")}</select>
          <small>意向等级类错误建议填上你认为的正确等级。</small></div>
        <div class="form-field"><label for="badcase-reason">错误原因 <span class="optional">选填</span></label>
          <textarea id="badcase-reason" rows="3" maxlength="2000" placeholder="例如：客户已明确具体到店时间，应判高意向"></textarea></div>
      </fieldset>
      <p id="badcase-error" class="form-error" role="alert"></p>
      <footer class="dialog-footer">
        <button id="badcase-unmark" type="button" class="button text-danger" hidden>取消标记</button>
        <button type="button" class="button secondary" data-close>取消</button>
        <button type="submit" class="button primary">保存标记</button>
      </footer>
    </form>`;
  const form = dialog.querySelector("form");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const row = dialog._row;
    try {
      await request("/analyses/" + currentBatchId + "/badcases", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          row_number: row.row_number,
          error_type: $("badcase-type").value,
          correct_intent_level: $("badcase-correct").value,
          reason: $("badcase-reason").value,
        }),
      });
      dialog.close();
      await refreshBadcases(currentBatchId);
      applyFilters();
      renderBadcaseSummary(currentBatchId);
      notify("已保存 Badcase 标记。");
    } catch (error) {
      $("badcase-error").textContent = error.message;
    }
  });
  dialog.querySelector("[data-close]").addEventListener("click", () => dialog.close());
  dialog.querySelector("#badcase-unmark").addEventListener("click", async () => {
    const row = dialog._row;
    if (!confirm("确定取消这条 Badcase 标记吗？")) return;
    try {
      await request("/analyses/" + currentBatchId + "/badcases/" + row.row_number, { method: "DELETE" });
      dialog.close();
      await refreshBadcases(currentBatchId);
      applyFilters();
      renderBadcaseSummary(currentBatchId);
      notify("已取消 Badcase 标记。");
    } catch (error) {
      $("badcase-error").textContent = error.message;
    }
  });
  dialog.addEventListener("click", event => {
    if (event.target === dialog) dialog.close();
  });
  return dialog;
}

async function exportBadcases() {
  if (currentBatchId === null) return;
  try {
    const response = await fetch("/api/analyses/" + currentBatchId + "/badcases/export");
    if (!response.ok) throw new Error("导出失败（" + response.status + "）");
    const blob = await response.blob();
    const disposition = response.headers.get("Content-Disposition") || "";
    let fileName = "Badcase清单.xlsx";
    const match = disposition.match(/filename\*=UTF-8''([^;]+)/);
    if (match) fileName = decodeURIComponent(match[1]);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = fileName;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    const savedPath = response.headers.get("X-Saved-Path");
    if (savedPath) {
      notify("Badcase 文件已同时保存到本地：" + decodeURIComponent(savedPath));
    }
  } catch (error) { notify(error.message, true); }
}

function fillFilterOptions(results) {
  const brand = $("analysis-brand").value;
  const item = brands.find(option => option.brand === brand);
  $("filter-validity-wrap").hidden = !(item?.enable_validity);
  const intentSelect = $("filter-intent");
  const current = intentSelect.value;
  intentSelect.replaceChildren(new Option("全部", ""));
  const seen = new Set();
  for (const row of results) {
    const level = (row.intent_level || "").trim();
    if (level && !seen.has(level)) {
      seen.add(level);
      intentSelect.append(new Option(level, level));
    }
  }
  if ([...intentSelect.options].some(option => option.value === current)) intentSelect.value = current;
}

function filterResults(results) {
  const status = $("filter-status").value;
  const validity = $("filter-validity").value;
  const intent = $("filter-intent").value;
  return results.filter(row =>
    (!status || row.status === status) &&
    (!validity || (row.validity || "") === validity) &&
    (!intent || (row.intent_level || "") === intent)
  );
}

function applyFilters() {
  if (currentBatchId === null) return;
  const results = allAnalysisResults;
  const body = $("analysis-results-body");
  body.replaceChildren();
  const batch = { brand: $("analysis-brand").value };
  const columns = analysisColumns(batch.brand);
  for (const row of filterResults(results)) {
    body.append(buildResultRow(row, columns));
  }
  renderBadcaseSummary(currentBatchId);
}

async function exportExcel() {
  if (currentBatchId === null) return;
  try {
    const response = await fetch("/api/analyses/" + currentBatchId + "/export");
    if (!response.ok) throw new Error("导出失败（" + response.status + "）");
    const blob = await response.blob();
    const disposition = response.headers.get("Content-Disposition") || "";
    let fileName = "AI质检结果.xlsx";
    const match = disposition.match(/filename\*=UTF-8''([^;]+)/);
    if (match) fileName = decodeURIComponent(match[1]);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = fileName;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    const savedPath = response.headers.get("X-Saved-Path");
    if (savedPath) {
      notify("文件已同时保存到本地：" + decodeURIComponent(savedPath));
    }
  } catch (error) { notify(error.message, true); }
}

async function retryFailed() {
  if (currentBatchId === null) return;
  const button = $("analysis-retry");
  button.disabled = true;
  button.textContent = "正在重试失败记录…";
  try {
    const batch = await request("/analyses/" + currentBatchId + "/retry-failed", { method: "POST" });
    showBatchHeader(batch);
    showProgress(batch);
    startPolling();
  } catch (error) {
    $("analysis-error").textContent = error.message;
    button.disabled = false;
    button.textContent = "重新分析失败记录";
  }
}
async function loadLatestBatch() {
  try {
    const batches = await request("/analyses");
    const batch = batches.find(item => item.upload_id === currentUploadId);
    if (!batch) { resetAnalysisState(); return; }
    currentBatchId = batch.id;
    showBatchHeader(batch);
    if (batch.status === "processing") {
      showProgress(batch);
      startPolling();
    } else {
      $("analysis-progress").hidden = true;
      await renderAnalysisResults(batch);
      startAsrPolling();
    }
  } catch { /* best effort */ }
}
export async function loadAnalysisOptions() {
  const version = ++optionsVersion;
  try {
    const options = await request("/analyses/options");
    if (version !== optionsVersion) return;
    llmConfigured = options.llm_configured;
    $("analysis-llm-note").textContent = llmConfigured
      ? "模型：" + (options.llm_model || "未设置")
      : "LLM API 未配置：需设置环境变量 LLM_API_BASE / LLM_API_KEY / LLM_MODEL 后重启服务";
    brands = options.brands;
    const select = $("analysis-brand");
    select.replaceChildren(new Option("请选择品牌", ""));
    for (const item of options.brands) select.append(new Option(item.brand, item.brand));
    if (options.brands.length === 1) select.value = options.brands[0].brand;
    updatePromptInfo();
    updateStartState();
    if (currentUploadId !== null) await loadLatestBatch();
  } catch { /* backend unavailable; retry on next visit */ }
}
export async function loadLatestUpload() {
  const version = ++loadVersion;
  try {
    const detail = await request("/uploads/latest");
    if (version !== loadVersion) return;
    if (detail) {
      renderResults(detail);
      await loadAnalysisOptions();
    } else {
      $("results-panel").hidden = true;
      $("analysis-panel").hidden = true;
    }
  } catch { /* no uploaded records yet */ }
}
export function initializeAnalysis() {
  $("upload-file").addEventListener("change", event => pickFile(event.target.files[0]));
  $("upload-clear").addEventListener("click", () => {
    selectedFile = null;
    $("upload-file").value = "";
    $("upload-meta").hidden = true;
    $("upload-clear").hidden = true;
    notify("");
    updateSubmitState();
  });
  $("upload-submit").addEventListener("click", submitUpload);
  const drop = $("upload-drop");
  drop.addEventListener("dragover", event => { event.preventDefault(); drop.classList.add("dragging"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("dragging"));
  drop.addEventListener("drop", event => {
    event.preventDefault();
    drop.classList.remove("dragging");
    pickFile(event.dataTransfer.files[0]);
  });
  $("analysis-brand").addEventListener("change", () => { updatePromptInfo(); updateStartState(); });
  $("analysis-export").addEventListener("click", exportExcel);
  $("analysis-retry").addEventListener("click", retryFailed);
  $("filter-status").addEventListener("change", applyFilters);
  $("filter-validity").addEventListener("change", applyFilters);
  $("filter-intent").addEventListener("change", applyFilters);
  $("analysis-start").addEventListener("click", async () => {
    const brand = $("analysis-brand").value;
    if (!brand || currentUploadId === null) return;
    $("analysis-start").disabled = true;
    $("analysis-error").textContent = "";
    try {
      const batch = await request("/analyses", {method:"POST", body: JSON.stringify({upload_id: currentUploadId, brand})});
      currentBatchId = batch.id;
      showBatchHeader(batch);
      showProgress(batch);
      startPolling();
    } catch (error) {
      $("analysis-error").textContent = error.message;
      updateStartState();
    }
  });
  $("asr-export").addEventListener("click", exportAsrExcel);
  const reloadAsr = () => loadAsrStatus();
  $("asr-filter-result").addEventListener("change", () => {
    // 重拉结果并渲染（简单起见重新走一遍 renderAsrResults 流程）
    (async () => {
      try { const data = await request("/asr/" + currentBatchId); await renderAsrResults(data.summary); } catch {}
    })();
  });
  $("asr-filter-type").addEventListener("change", reloadAsr);
  $("asr-filter-badcase").addEventListener("change", reloadAsr);
}

// ---------------- ASR / 对话一致性风险检测（独立模块） ----------------
let asrTimer = null;
let allAsrResults = [];
function stopAsrPolling() { if (asrTimer !== null) { clearInterval(asrTimer); asrTimer = null; } }
function resetAsrState() {
  stopAsrPolling();
  allAsrResults = [];
  $("asr-panel").hidden = true;
  $("asr-results-wrap").hidden = true;
  $("asr-progress").hidden = true;
  $("asr-error").textContent = "";
  $("asr-export").hidden = true;
}
async function loadAsrStatus() {
  if (currentBatchId === null) return;
  try {
    const data = await request("/asr/" + currentBatchId);
    const batch = data.batch;
    if (!batch) { $("asr-panel").hidden = true; return; }
    $("asr-panel").hidden = false;
    $("asr-batch-info").textContent = "ASR Prompt " + (batch.prompt_version || "");
    if (batch.status === "processing" || batch.status === "pending") {
      const done = batch.success_count + batch.error_count;
      const pct = batch.total_count ? Math.round(done / batch.total_count * 100) : 0;
      $("asr-progress-fill").style.width = pct + "%";
      $("asr-progress-text").textContent = "ASR 已分析 " + done + " / " + batch.total_count;
      $("asr-progress").hidden = false;
      return;
    }
    $("asr-progress").hidden = true;
    await renderAsrResults(data.summary);
  } catch { /* transient */ }
}
function startAsrPolling() {
  stopAsrPolling();
  asrTimer = setInterval(async () => {
    try {
      await loadAsrStatus();
      const data = await request("/asr/" + currentBatchId);
      if (data.batch && (data.batch.status === "done" || data.batch.status === "error")) stopAsrPolling();
    } catch { /* keep polling */ }
  }, 2000);
}
async function renderAsrResults(summary) {
  const body = $("asr-results-body");
  const stats = $("asr-stats");
  stats.hidden = false;
  stats.innerHTML = "";
  const items = [
    ["总通话", summary.total || 0],
    ["正常", summary["正常"] || 0],
    ["未影响", summary["疑似异常-未影响"] || 0],
    ["已纠正", summary["疑似异常-已纠正"] || 0],
    ["已影响", summary["疑似异常-已影响"] || 0],
    ["仅单字", summary["无法判断-客户仅单字回应"] || 0],
    ["未接通/无回应", summary["无法判断-其他"] || 0],
  ];
  for (const [label, count] of items) {
    const chip = document.createElement("span");
    chip.className = "asr-chip" + (label === "已影响" && count > 0 ? " asr-bad" : "");
    chip.textContent = label + " " + count;
    stats.append(chip);
  }
  const resultFilter = $("asr-filter-result").value;
  const badcaseOnly = $("asr-filter-badcase").checked;
  const typeFilter = $("asr-filter-type").value;
  const params = new URLSearchParams();
  if (resultFilter === "abnormal") params.set("only_abnormal", "true");
  else if (resultFilter) params.set("risk_result", resultFilter);
  if (badcaseOnly) params.set("badcase_only", "true");
  if (typeFilter) params.set("risk_type", typeFilter);
  allAsrResults = await request("/asr/" + currentBatchId + "/results?" + params.toString());
  $("asr-filters").hidden = false;
  $("asr-export").hidden = false;
  body.replaceChildren();
  if (allAsrResults.length === 0) {
    $("asr-results-wrap").hidden = true;
    return;
  }
  $("asr-results-wrap").hidden = false;
  for (const row of allAsrResults) {
    const tr = document.createElement("tr");
    const c = (text, cls) => { const cell = document.createElement("td"); if (cls) cell.className = cls; cell.textContent = text; return cell; };
    tr.append(c(row.lead_id || "—"), c(row.phone || "—"));
    const resultCell = c(row.asr_risk_result || row.status || "");
    if (row.asr_risk_result === "疑似异常-已影响") resultCell.className = "asr-bad";
    tr.append(resultCell);
    tr.append(c(row.asr_is_badcase ? "是" : "否"));
    tr.append(c(row.asr_risk_type || "—"));
    tr.append(c(row.asr_risk_entity || "—"));
    tr.append(c(row.asr_customer_expression || "—"));
    tr.append(c(row.asr_robot_understanding || "—"));
    tr.append(c(row.asr_reason || "—"));
    body.append(tr);
  }
}
async function exportAsrExcel() {
  if (currentBatchId === null) return;
  try {
    const response = await fetch("/api/asr/" + currentBatchId + "/export");
    if (!response.ok) throw new Error("导出失败");
    const blob = await response.blob();
    const disposition = response.headers.get("Content-Disposition") || "";
    let fileName = "ASR风险检测.xlsx";
    const match = disposition.match(/filename\*=UTF-8''([^;]+)/);
    if (match) fileName = decodeURIComponent(match[1]);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = fileName;
    document.body.append(link); link.click(); link.remove();
    URL.revokeObjectURL(url);
  } catch (error) { notify(error.message, true); }
}
export { resetAsrState, startAsrPolling, loadAsrStatus, exportAsrExcel };
