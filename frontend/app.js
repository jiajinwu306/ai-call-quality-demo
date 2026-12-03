import {initializeRules, loadRules} from "./rules.js?v=9";
import {initializeAnalysis, loadLatestUpload} from "./analysis.js?v=9";
import {initializePrompts, loadPrompts} from "./prompts.js?v=9";
import {initializeHistory, loadHistory} from "./history.js?v=9";
"use strict";
const pages = ["analysis", "rules", "prompts", "history", "settings"];
const labels = {analysis: "文件分析", rules: "质检标准管理", prompts: "Prompt管理", history: "历史记录", settings: "系统设置"};
function renderPage() {
  const requested = location.hash.slice(1);
  const active = pages.includes(requested) ? requested : "analysis";
  for (const page of pages) {
    document.getElementById(page).hidden = page !== active;
    const link = document.querySelector('[data-page="' + page + '"]');
    if (page === active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  document.getElementById("breadcrumb").textContent = labels[active];
  if (active === "rules") loadRules();
  if (active === "analysis") loadLatestUpload();
  if (active === "prompts") loadPrompts();
  if (active === "history") loadHistory();
  document.title = labels[active] + " · AI外呼智能质检辅助工具";
}
async function checkConnection() {
  const status = document.getElementById("connection");
  try {
    const response = await fetch("/api/health", {signal: AbortSignal.timeout(5000), cache: "no-store"});
    if (!response.ok) throw new Error("Service unavailable");
    const result = await response.json();
    if (result.status !== "ok" || result.database !== "ok") throw new Error("Database unavailable");
    status.textContent = "● 服务已连接";
    status.dataset.state = "ok";
  } catch {
    status.textContent = "服务未连接，请检查后端是否启动并刷新页面";
    status.dataset.state = "error";
  }
}
initializeRules();
initializeAnalysis();
initializePrompts();
initializeHistory();
window.addEventListener("hashchange", renderPage);
renderPage();
checkConnection();
