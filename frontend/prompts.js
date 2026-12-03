import {request} from "./api.js";
const $ = id => document.getElementById(id);
let editingId = null;
let saving = false;
let toggling = null;
let loadVersion = 0;
function notify(message, error = false) {
  $("prompts-notice").textContent = message;
  $("prompts-notice").classList.toggle("error", error);
}
function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function localDate(raw) {
  const date = new Date(raw.replace(" ", "T") + "Z");
  return Number.isNaN(date.getTime()) ? raw : date.toLocaleString("zh-CN", {hour12:false});
}
function suggestNextVersion(version) {
  const match = /^V?(\d+)\.(\d+)$/.exec(String(version || "").trim());
  if (match) return "V" + match[1] + "." + (Number(match[2]) + 1);
  const base = String(version || "").trim();
  return base ? base + "-新版本" : "V1.0";
}
function statusBadge(status) {
  const badge = node("span", status === "enabled" ? "使用中" : "已停用", status === "enabled" ? "rule-badge" : "rule-badge incomplete");
  return badge;
}
function renderRow(prompt) {
  const tr = document.createElement("tr");
  tr.append(node("td", prompt.brand), node("td", prompt.name), node("td", prompt.version));
  const statusCell = node("td");
  statusCell.append(statusBadge(prompt.status));
  const timeCell = node("td", localDate(prompt.updated_time || prompt.created_time));
  timeCell.className = "time-cell";
  tr.append(statusCell, timeCell);
  const actions = node("td", undefined, "row-actions");
  const view = node("button", "查看", "button secondary");
  view.type = "button";
  view.addEventListener("click", () => openView(prompt.id));
  const edit = node("button", "编辑", "button secondary");
  edit.type = "button";
  edit.addEventListener("click", () => openEditor(prompt));
  const toggle = node("button", prompt.status === "enabled" ? "停用" : "启用", prompt.status === "enabled" ? "button secondary" : "button primary");
  toggle.type = "button";
  toggle.addEventListener("click", () => toggleStatus(prompt));
  actions.append(view, edit, toggle);
  tr.append(actions);
  return tr;
}
export async function loadPrompts() {
  const version = ++loadVersion;
  $("prompts-state").hidden = false;
  $("prompts-state-text").textContent = "正在读取 Prompt…";
  $("prompts-retry").hidden = true;
  $("prompts-empty").hidden = true;
  $("prompts-list").hidden = true;
  $("prompts-body").replaceChildren();
  try {
    const prompts = await request("/prompts");
    if (version !== loadVersion) return;
    $("prompts-state").hidden = true;
    if (prompts.length === 0) { $("prompts-empty").hidden = false; return; }
    $("prompts-list").hidden = false;
    $("prompts-body").replaceChildren(...prompts.map(renderRow));
  } catch (error) {
    if (version !== loadVersion) return;
    $("prompts-state-text").textContent = error.message;
    $("prompts-retry").hidden = false;
  }
}
function openEditor(prompt = null) {
  editingId = prompt?.id ?? null;
  $("prompt-editor-title").textContent = prompt ? "编辑 Prompt（保存为新版本）" : "新增 Prompt";
  $("prompt-brand").value = prompt?.brand || "";
  $("prompt-brand").disabled = Boolean(prompt);
  $("prompt-name").value = prompt?.name || "";
  $("prompt-version").value = prompt ? suggestNextVersion(prompt.version) : "V1.0";
  $("prompt-version-note").textContent = prompt
    ? "当前版本 " + prompt.version + "；保存后生成新版本，原版本自动停用。"
    : "新增时默认 V1.0；编辑内容会保存为新版本。";
  $("prompt-system").value = prompt?.system_prompt || "";
  $("prompt-user").value = prompt?.user_prompt || "";
  $("prompt-error").textContent = "";
  $("prompt-dialog").showModal();
  $("prompt-brand").focus();
}
function closeEditor() {
  if (!saving) $("prompt-dialog").close();
}
async function openView(promptId) {
  try {
    const prompt = await request("/prompts/" + promptId);
    $("prompt-view-title").textContent = prompt.name + " · " + prompt.version + " · " + prompt.brand;
    const body = $("prompt-view-body");
    body.replaceChildren();
    const system = node("div", undefined, "view-block");
    system.append(node("h4", "System 角色"), node("pre", prompt.system_prompt));
    const user = node("div", undefined, "view-block");
    user.append(node("h4", "用户模板"), node("pre", prompt.user_prompt));
    body.append(system, user);
    $("prompt-view").showModal();
  } catch (error) { notify(error.message, true); }
}
async function toggleStatus(prompt) {
  if (toggling !== null) return;
  toggling = prompt.id;
  const target = prompt.status === "enabled" ? "disabled" : "enabled";
  try {
    await request("/prompts/" + prompt.id + "/status", {method:"PUT", body:JSON.stringify({status: target})});
    notify(target === "enabled" ? "Prompt 已启用。" : "Prompt 已停用。");
    await loadPrompts();
  } catch (error) { notify(error.message, true); }
  finally { toggling = null; }
}
export function initializePrompts() {
  $("prompts-add").addEventListener("click", () => openEditor());
  $("prompts-empty-add").addEventListener("click", () => openEditor());
  $("prompts-retry").addEventListener("click", loadPrompts);
  $("prompt-cancel").addEventListener("click", closeEditor);
  $("prompt-dialog").addEventListener("cancel", event => { event.preventDefault(); closeEditor(); });
  $("prompt-view-close").addEventListener("click", () => $("prompt-view").close());
  $("prompt-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    const payload = Object.fromEntries(["brand","name","version","system_prompt","user_prompt"].map(
      key => [key, $("prompt-" + key).value.trim()]
    ));
    if (!payload.brand || !payload.name || !payload.version || !payload.system_prompt || !payload.user_prompt) {
      $("prompt-error").textContent = "所有字段均不能只包含空格。";
      return;
    }
    saving = true;
    $("prompt-editor-fields").disabled = true;
    $("prompt-save").disabled = true;
    $("prompt-save").textContent = "正在保存…";
    $("prompt-error").textContent = "";
    try {
      await request("/prompts" + (editingId === null ? "" : "/" + editingId), {
        method: editingId === null ? "POST" : "PUT", body: JSON.stringify(payload)
      });
      $("prompt-dialog").close();
      notify(editingId === null ? "Prompt 已创建。" : "新版本已保存并启用。");
      await loadPrompts();
    } catch (error) { $("prompt-error").textContent = error.message; }
    finally {
      saving = false;
      $("prompt-editor-fields").disabled = false;
      $("prompt-save").disabled = false;
      $("prompt-save").textContent = "保存";
    }
  });
}
