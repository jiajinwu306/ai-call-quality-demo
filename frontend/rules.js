import {request} from "./api.js";
const $ = id => document.getElementById(id);
const fields = ["name","description","validity_rules","intent_rules"];
let editingId = null;
let original = "";
let saving = false;
let deleting = false;
let pendingDelete = null;
let loadVersion = 0;
function values() {
  return Object.fromEntries(fields.map(name => [name,$("rule-" + name).value]));
}
function state() {
  return {...values(), enable_validity: $("rule-enable_validity").checked};
}
function dirty() { return JSON.stringify(state()) !== original; }
function notify(message, error = false) {
  $("rules-notice").textContent = message;
  $("rules-notice").classList.toggle("error", error);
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
function renderCard(rule) {
  const card = node("article", undefined, "panel rule-card");
  const header = node("div", undefined, "rule-card-heading");
  header.append(node("h3", rule.name));
  const complete = rule.validity_rules.trim() && rule.intent_rules.trim();
  header.append(node("span", complete ? "已配置" : "待补充", complete ? "rule-badge" : "rule-badge incomplete"));
  card.append(header, node("p", rule.description || "暂无规则描述", "rule-description"));
  const previews = node("div", undefined, "rule-previews");
  for (const [key,label] of [["validity_rules","有效性判断"],["intent_rules","意向等级判断"]]) {
    const part = node("div");
    part.append(node("h4",label),node("p",rule[key] || "请编辑并补充标准"));
    previews.append(part);
  }
  card.append(previews);
  const footer = node("div", undefined, "rule-card-footer");
  footer.append(node("small", "创建于 " + localDate(rule.created_time)));
  const actions = node("div", undefined, "rule-actions");
  const edit = node("button", "查看 / 编辑", "button secondary");
  edit.type = "button";
  edit.setAttribute("aria-label", "查看或编辑" + rule.name + "的标准");
  edit.addEventListener("click", async () => {
    edit.disabled = true;
    try { openEditor(await request("/quality-rules/" + rule.id)); }
    catch (error) { notify(error.message, true); }
    finally { edit.disabled = false; }
  });
  const remove = node("button", "删除", "button text-danger");
  remove.type = "button";
  remove.setAttribute("aria-label", "删除" + rule.name + "的标准");
  remove.addEventListener("click", () => {
    pendingDelete = rule.id;
    $("delete-brand").textContent = rule.name;
    $("delete-error").textContent = "";
    $("delete-dialog").showModal();
    $("delete-cancel").focus();
  });
  actions.append(edit, remove);
  footer.append(actions);
  card.append(footer);
  return card;
}
export async function loadRules() {
  const version = ++loadVersion;
  $("rules-state").hidden = false;
  $("rules-state-text").textContent = "正在读取质检标准…";
  $("rules-retry").hidden = true;
  $("rules-empty").hidden = true;
  $("rules-list").replaceChildren();
  $("rules-count").textContent = "";
  try {
    const rules = await request("/quality-rules");
    if (version !== loadVersion) return;
    $("rules-state").hidden = true;
    $("rules-count").textContent = "共 " + rules.length + " 套标准";
    $("rules-empty").hidden = rules.length !== 0;
    $("rules-list").replaceChildren(...rules.map(renderCard));
  } catch (error) {
    if (version !== loadVersion) return;
    $("rules-state-text").textContent = error.message;
    $("rules-retry").hidden = false;
  }
}
function openEditor(rule = null) {
  editingId = rule?.id ?? null;
  $("editor-title").textContent = rule ? "编辑质检标准" : "新增质检标准";
  for (const field of fields) $("rule-" + field).value = rule?.[field] || "";
  $("rule-enable_validity").checked = rule ? Boolean(rule.enable_validity) : true;
  original = JSON.stringify(state());
  $("editor-error").textContent = "";
  $("discard-changes").hidden = true;
  $("rule-dialog").showModal();
  $("rule-name").focus();
}
function closeEditor() {
  if (saving) return;
  if (dirty()) { $("discard-changes").hidden = false; $("keep-editing").focus(); }
  else $("rule-dialog").close();
}
export function initializeRules() {
  $("rules-add").addEventListener("click", () => openEditor());
  $("rules-empty-add").addEventListener("click", () => openEditor());
  $("rules-retry").addEventListener("click", loadRules);
  $("editor-cancel").addEventListener("click", closeEditor);
  $("rule-dialog").addEventListener("cancel", event => {event.preventDefault();closeEditor();});
  $("keep-editing").addEventListener("click", () => {$("discard-changes").hidden = true;$("rule-name").focus();});
  $("discard-confirm").addEventListener("click", () => {if (!saving) $("rule-dialog").close();});
  window.addEventListener("beforeunload", event => {
    if ($("rule-dialog").open && (saving || dirty())) {event.preventDefault();event.returnValue = "";}
  });
  $("rule-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (saving) return;
    const payload = Object.fromEntries(Object.entries(values()).map(([key,value]) => [key,value.trim()]));
    payload.enable_validity = $("rule-enable_validity").checked;
    if (!payload.name || !payload.validity_rules || !payload.intent_rules) {
      $("editor-error").textContent = "品牌名称、有效性判断标准和意向等级判断标准不能只包含空格。";
      return;
    }
    saving = true;
    $("editor-fields").disabled = true;
    $("editor-save").disabled = true;
    $("editor-cancel").disabled = true;
    $("discard-changes").hidden = true;
    $("editor-save").textContent = "正在保存…";
    $("editor-error").textContent = "";
    try {
      await request("/quality-rules" + (editingId === null ? "" : "/" + editingId), {
        method:editingId === null ? "POST" : "PUT", body:JSON.stringify(payload)
      });
      $("rule-dialog").close();
      notify("标准已保存。");
      await loadRules();
    } catch (error) { $("editor-error").textContent = error.message; }
    finally {
      saving = false;
      $("editor-fields").disabled = false;
      $("editor-save").disabled = false;
      $("editor-cancel").disabled = false;
      $("editor-save").textContent = "保存标准";
    }
  });
  $("delete-cancel").addEventListener("click", () => {if (!deleting) $("delete-dialog").close();});
  $("delete-dialog").addEventListener("cancel", event => {if (deleting) event.preventDefault();});
  $("delete-confirm").addEventListener("click", async () => {
    if (deleting || pendingDelete === null) return;
    deleting = true;
    $("delete-confirm").disabled = true;
    $("delete-cancel").disabled = true;
    $("delete-confirm").textContent = "正在删除…";
    try {
      await request("/quality-rules/" + pendingDelete, {method:"DELETE"});
      $("delete-dialog").close();
      pendingDelete = null;
      notify("标准已删除。");
      await loadRules();
    } catch (error) { $("delete-error").textContent = error.message; }
    finally {
      deleting = false;
      $("delete-confirm").disabled = false;
      $("delete-cancel").disabled = false;
      $("delete-confirm").textContent = "确认删除";
    }
  });
}
