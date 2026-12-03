"""Badcase 闭环——人工标记 AI 判断错误，沉淀优化数据。

- 同一批次同一行重复标记 = 更新（upsert），不产生重复记录；
- 错误类型限定 5 类；正确意向等级为可选；原因/备注可选；
- 导出沿用「保存到本地 exports 目录」的既有机制。
"""
import io

from openpyxl import Workbook

from app.core.database import connect
from app.services.analysis_service import AnalysisError

ERROR_TYPES = ["意向判断错误", "有效性判断错误", "流程错误", "知识错误", "其他"]
INTENT_LEVELS = ["高意向", "有意向", "意向待定", "无意向"]

def _require_batch(connection, batch_id) -> dict:
    batch = connection.execute(
        "SELECT id, brand, upload_id FROM analysis_batches WHERE id = ?", (batch_id,)
    ).fetchone()
    if batch is None:
        raise AnalysisError(f"分析任务不存在（ID {batch_id}）。")
    return dict(batch)

def mark_badcase(batch_id: int, row_number: int, error_type: str,
                 correct_intent_level: str = "", reason: str = "") -> dict:
    """标记（或更新）某行为 Badcase。返回保存后的记录。"""
    error_type = (error_type or "").strip()
    if error_type not in ERROR_TYPES:
        raise AnalysisError(f"无效的错误类型「{error_type}」，可选：{'、'.join(ERROR_TYPES)}。")
    with connect() as connection:
        _require_batch(connection, batch_id)
        connection.execute(
            """INSERT INTO badcases (batch_id, row_number, error_type, correct_intent_level, reason, updated_time)
               VALUES (?, ?, ?, ?, ?, datetime('now', 'localtime'))
               ON CONFLICT(batch_id, row_number) DO UPDATE SET
                   error_type = excluded.error_type,
                   correct_intent_level = excluded.correct_intent_level,
                   reason = excluded.reason,
                   updated_time = excluded.updated_time""",
            (batch_id, row_number, error_type, (correct_intent_level or "").strip(),
             (reason or "").strip()),
        )
        return _row_dict(connection, batch_id, row_number)

def unmark_badcase(batch_id: int, row_number: int) -> bool:
    """取消标记。返回是否真的删除了记录。"""
    with connect() as connection:
        cursor = connection.execute(
            "DELETE FROM badcases WHERE batch_id = ? AND row_number = ?", (batch_id, row_number)
        )
        return cursor.rowcount > 0

def list_badcases(batch_id: int) -> list[dict]:
    """按批次列出全部已标记 Badcase，附带手机号/线索ID/原判/AI判。"""
    with connect() as connection:
        return [dict(row) for row in connection.execute(
            """SELECT b.row_number, b.error_type, b.correct_intent_level, b.reason,
                      b.created_time, b.updated_time,
                      c.phone, c.lead_id, c.intent_level AS original_intent_level,
                      r.intent_level AS ai_intent_level
               FROM badcases b
               LEFT JOIN analysis_batches ab ON ab.id = b.batch_id
               LEFT JOIN conversations c ON c.upload_id = ab.upload_id AND c.row_number = b.row_number
               LEFT JOIN analysis_results r ON r.batch_id = b.batch_id AND r.row_number = b.row_number
               WHERE b.batch_id = ?
               ORDER BY b.row_number""",
            (batch_id,),
        )]

def badcase_stats(batch_id: int) -> dict:
    """按错误类型统计本批已标记 Badcase。"""
    with connect() as connection:
        rows = connection.execute(
            "SELECT error_type, COUNT(*) AS n FROM badcases WHERE batch_id = ? GROUP BY error_type",
            (batch_id,),
        ).fetchall()
    by_type = {error_type: 0 for error_type in ERROR_TYPES}
    total = 0
    for row in rows:
        by_type[row["error_type"]] = row["n"]
        total += row["n"]
    return {"total": total, "by_type": by_type}

def _row_dict(connection, batch_id: int, row_number: int) -> dict:
    row = connection.execute(
        """SELECT b.row_number, b.error_type, b.correct_intent_level, b.reason,
                  b.created_time, b.updated_time,
                  c.phone, c.lead_id, c.intent_level AS original_intent_level,
                  r.intent_level AS ai_intent_level
           FROM badcases b
           LEFT JOIN analysis_batches ab ON ab.id = b.batch_id
           LEFT JOIN conversations c ON c.upload_id = ab.upload_id AND c.row_number = b.row_number
           LEFT JOIN analysis_results r ON r.batch_id = b.batch_id AND r.row_number = b.row_number
           WHERE b.batch_id = ? AND b.row_number = ?""",
        (batch_id, row_number),
    ).fetchone()
    return dict(row)

def export_badcases_xlsx(batch_id: int) -> tuple[io.BytesIO, str]:
    """导出 Badcase 清单 xlsx；返回 (bytes_io, 文件名)。"""
    with connect() as connection:
        batch = _require_batch(connection, batch_id)
    items = list_badcases(batch_id)
    columns = ["线索ID", "客户手机号", "原意向等级", "AI意向等级", "错误类型",
               "人工正确值", "错误原因", "标记时间"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Badcase清单"
    sheet.append(columns)
    for item in items:
        sheet.append([
            item.get("lead_id") or "",
            item.get("phone") or "",
            item.get("original_intent_level") or "",
            item.get("ai_intent_level") or "",
            item.get("error_type") or "",
            item.get("correct_intent_level") or "",
            item.get("reason") or "",
            item.get("updated_time") or "",
        ])
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return buffer, f"Badcase清单_{batch['brand']}_{batch_id}.xlsx"
