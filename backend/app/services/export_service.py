"""brand-driven Excel export of AI analysis results.

- Brand export config (enable_validity + export_fields) lives on quality_rules,
  so adding a new car brand only requires configuring that row — no code change.
- Export only the rows that need re-checking (AI intent level differs from the
  original one), consistent with the web review list — no full dump.
- Columns are the brand's core fields plus conversation text; raw business
  columns from the uploaded Excel are NOT appended (keeps the file clean).
"""
import io
import json

from openpyxl import Workbook

from app.core.database import connect
from app.services import analysis_service
from app.services.analysis_service import AnalysisError

_FIELD_LABELS = {
    "lead_id": "线索ID",
    "phone": "客户手机号",
    "original_intent_level": "原意向等级",
    "validity": "有效性",
    "validity_reason": "有效性原因",
    "intent_level": "AI意向等级",
    "intent_reason": "意向判断依据",
    "status": "状态",
}

def get_export_config(brand: str) -> dict:
    """返回品牌导出的字段配置：{enable_validity, export_fields}。"""
    with connect() as connection:
        row = connection.execute(
            "SELECT enable_validity, export_fields FROM quality_rules WHERE name = ?", (brand,)
        ).fetchone()
    if row is None:
        raise AnalysisError(f"品牌「{brand}」不存在，无法导出。")
    export_fields = []
    if (row["export_fields"] or "").strip():
        try:
            export_fields = json.loads(row["export_fields"])
        except Exception:
            export_fields = []
    return {
        "enable_validity": bool(row["enable_validity"]),
        "export_fields": export_fields,
    }

def build_export_xlsx(batch_id: int) -> tuple[io.BytesIO, str]:
    """按品牌配置生成 xlsx；只导出需要复核的行（AI 与原判不一致）。返回 (bytes_io, 文件名)。"""
    with connect() as connection:
        batch = connection.execute(
            "SELECT * FROM analysis_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        if batch is None:
            raise AnalysisError(f"分析任务不存在（ID {batch_id}）。")
        rows = [dict(row) for row in connection.execute(
            """SELECT r.row_number, r.status, r.validity, r.validity_reason, r.intent_level,
                      r.intent_reason, r.error_message, r.conversation,
                      c.lead_id, c.phone, c.intent_level AS original_intent_level
               FROM analysis_results r
               LEFT JOIN conversations c ON c.upload_id = ? AND c.row_number = r.row_number
               WHERE r.batch_id = ? ORDER BY r.row_number""",
            (batch["upload_id"], batch_id),
        )]

    # 与网页复核列表保持同一口径：只导出 AI 意向等级与原判断不一致的行
    mismatch_rows = analysis_service.get_results(batch_id, only_mismatch=True)
    mismatch_numbers = {row["row_number"] for row in mismatch_rows}

    config = get_export_config(batch["brand"])
    default_fields = [
        "lead_id", "phone", "original_intent_level", "validity", "validity_reason",
        "intent_level", "intent_reason", "status",
    ] if config["enable_validity"] else [
        "lead_id", "phone", "original_intent_level", "intent_level", "intent_reason", "status",
    ]
    export_fields = config["export_fields"] or default_fields
    if not config["enable_validity"]:
        export_fields = [f for f in export_fields if f not in ("validity", "validity_reason")]

    # 组装导出行：核心字段 + 对话内容，不带原始业务列
    export_rows = []
    for row in rows:
        if row["row_number"] not in mismatch_numbers:
            continue
        line: dict[str, object] = {}
        for field in export_fields:
            if field == "status":
                line[_FIELD_LABELS[field]] = {
                    "success": "成功", "error": "失败", "pending": "待分析", "processing": "分析中",
                }.get(row.get("status") or "", row.get("status") or "")
            elif field == "lead_id":
                line[_FIELD_LABELS[field]] = row.get("lead_id") or ""
            elif field == "phone":
                line[_FIELD_LABELS[field]] = row.get("phone") or ""
            elif field == "original_intent_level":
                line[_FIELD_LABELS[field]] = row.get("original_intent_level") or ""
            else:
                line[_FIELD_LABELS[field]] = row.get(field) or ""
        line["对话内容"] = row.get("conversation") or ""
        export_rows.append(line)

    buffer = io.BytesIO()
    # 用 openpyxl 直接生成：手机号、线索ID等标识符按文本写入，
    # 避免 pandas 把纯数字字符串推断成数值（丢前导零 / 变科学计数法）。
    columns = list(export_rows[0].keys()) if export_rows else []
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "AI质检结果"
    sheet.append(columns)
    for row in export_rows:
        sheet.append([row.get(column, "") for column in columns])
    workbook.save(buffer)
    buffer.seek(0)
    file_name = f"AI质检结果_{batch['brand']}_{batch_id}.xlsx"
    return buffer, file_name
