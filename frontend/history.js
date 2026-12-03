import {request} from "./api.js";
const $ = id => document.getElementById(id);
let loadVersion = 0;
function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function localTime(raw) {
  const date = new Date(raw.replace(" ", "T") + "Z");
  return Number.isNaN(date.getTime()) ? raw : date.toLocaleString("zh-CN", {hour12:false});
}
function statusCell(batch) {
  if (batch.status === "processing") return node("td", "分析中", "status-run");
  if (batch.error_count > 0) return node("td", "已完成（部分失败）", "status-warn");
  return node("td", "已完成", "status-ok");
}
export async function loadHistory() {
  const version = ++loadVersion;
  $("history-state").hidden = false;
  $("history-state-text").textContent = "正在读取历史记录…";
  $("history-retry").hidden = true;
  $("history-empty").hidden = true;
  $("history-list").hidden = true;
  $("history-body").replaceChildren();
  $("history-notice").textContent = "";
  try {
    const batches = await request("/analyses");
    if (version !== loadVersion) return;
    $("history-state").hidden = true;
    if (batches.length === 0) { $("history-empty").hidden = false; return; }
    $("history-list").hidden = false;
    for (const batch of batches) {
      const tr = document.createElement("tr");
      tr.append(
        node("td", localTime(batch.created_time)),
        node("td", batch.brand),
        node("td", batch.prompt_version),
        node("td", String(batch.total_count)),
        node("td", String(batch.success_count)),
        node("td", String(batch.error_count)),
        statusCell(batch),
      );
      $("history-body").append(tr);
    }
  } catch (error) {
    if (version !== loadVersion) return;
    $("history-state-text").textContent = error.message;
    $("history-retry").hidden = false;
  }
}
export function initializeHistory() {
  $("history-retry").addEventListener("click", loadHistory);
}
