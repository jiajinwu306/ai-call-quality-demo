const fieldLabels = {name:"品牌名称", description:"规则描述", validity_rules:"有效性判断标准", intent_rules:"意向等级判断标准"};
export async function request(path, options = {}) {
  let response;
  try {
    response = await fetch("/api" + path, {
      ...options, cache:"no-store", signal:AbortSignal.timeout(15000),
      headers:{"Content-Type":"application/json", ...options.headers}
    });
  } catch {
    throw new Error(options.method
      ? "未收到服务响应，操作结果尚未确认。请先刷新列表核对，避免重复提交。"
      : "无法连接服务，请检查后端是否启动，然后重试。");
  }
  if (response.status === 204) return null;
  let data;
  try { data = await response.json(); } catch { throw new Error("服务返回异常，请刷新页面后重试。"); }
  if (!response.ok) {
    const message = Array.isArray(data.detail)
      ? data.detail.map(item => (fieldLabels[item.loc.at(-1)] || "输入内容") + "不符合要求，请检查是否为空或超过长度限制。").join(" ")
      : data.detail;
    throw new Error(message || "操作失败，请稍后重试。");
  }
  return data;
}
export async function uploadForm(path, formData) {
  let response;
  try {
    response = await fetch("/api" + path, {
      method:"POST", body:formData, cache:"no-store", signal:AbortSignal.timeout(60000)
    });
  } catch {
    throw new Error("上传超时或无法连接服务，请确认后端已启动后重试。");
  }
  let data = null;
  try { data = await response.json(); } catch { /* 204 or empty body */ }
  if (!response.ok) {
    throw new Error(data?.detail || "上传失败，请稍后重试。");
  }
  return data;
}
