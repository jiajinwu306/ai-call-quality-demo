"""Upload and parse conversation records from .xlsx files.

Supported formats:
1. Real export format: the first sheet has a header row; the conversation
   content column and the intent-level column are located by header name
   (e.g. the export puts 对话内容 in column N and 意向等级 in column S).
2. Simple format (backwards compatible): no header row; the first column is
   the conversation content and each row is one call record.

Parsed records are stored in the database so a page refresh does not lose them.
"""
import io
import json

import pandas as pd

from app.core.database import connect

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ROWS = 10000
MAX_HEADER_SCAN_ROWS = 10
# More specific names come first so they win over generic ones.
CONVERSATION_HEADERS = [
    "对话内容", "通话内容", "对话记录", "通话记录", "对话文本", "聊天内容", "记录内容",
    "对话", "内容", "文本",
    "transcript", "dialogue", "dialog", "conversation", "content", "record", "text",
]
INTENT_HEADERS = [
    "意向等级", "客户意向等级", "意向级别", "意向等级（原表）",
    "intent_level", "intent level", "intent", "intention",
]
LEAD_HEADERS = [
    "线索id", "线索编号", "线索",
    "lead_id", "lead id",
]
PHONE_HEADERS = [
    "客户手机号", "手机号", "手机号码", "联系电话", "客户电话", "客户手机",
    "phone", "mobile",
]
STATUS_HEADERS = [
    "通话状态", "呼叫状态", "通话结果",
    "call_status", "call status", "status",
]

def _norm(value) -> str:
    return str(value).strip().lower()

def _find_column(header_row, keywords) -> int | None:
    for keyword in keywords:
        for column, value in enumerate(header_row):
            if _norm(value) == keyword:
                return column
    return None

def _find_header_row(values):
    """Locate the header row by looking for a known header cell in early rows."""
    for index in range(min(MAX_HEADER_SCAN_ROWS, len(values))):
        row = values.iloc[index]
        if _find_column(row, CONVERSATION_HEADERS) is not None or _find_column(row, INTENT_HEADERS) is not None:
            return index
    return None

def parse_conversation_file(content: bytes, file_name: str) -> list[dict]:
    """Return conversation records in file order.

    Each record: {content, intent_level, lead_id, phone}.
    """
    if len(content) > MAX_FILE_BYTES:
        raise ValueError(f"文件大小超过限制（最大 {MAX_FILE_BYTES // 1024 // 1024} MB）。")
    try:
        frame = pd.read_excel(io.BytesIO(content), header=None, dtype=str, engine="openpyxl")
    except Exception:
        raise ValueError("无法读取该 Excel 文件，请确认文件未损坏且为 .xlsx 格式。")
    if frame.empty or frame.shape[1] < 1:
        raise ValueError("文件中没有可读取的对话记录。")
    values = frame.fillna("")
    header_row = _find_header_row(values)
    if header_row is not None:
        header = values.iloc[header_row]
        conversation_column = _find_column(header, CONVERSATION_HEADERS)
        if conversation_column is None:
            raise ValueError("未找到「对话内容」列，请确认表头包含「对话内容」。")
        intent_column = _find_column(header, INTENT_HEADERS)
        lead_column = _find_column(header, LEAD_HEADERS)
        phone_column = _find_column(header, PHONE_HEADERS)
        status_column = _find_column(header, STATUS_HEADERS)
        data = values.iloc[header_row + 1:]
    else:
        conversation_column = 0
        intent_column = lead_column = phone_column = status_column = None
        data = values
    records: list[dict] = []
    for _, row in data.iterrows():
        conversation = str(row[conversation_column] or "").strip()
        if not conversation:
            continue
        def cell(column):
            if column is None or column >= len(row):
                return ""
            return str(row[column] or "").strip()
        raw = {}
        if header_row is not None:
            # 保留整行原始业务字段，供导出与复核时按需使用
            for column, name in enumerate(header):
                label = str(name or "").strip()
                if label:
                    raw[label] = cell(column)
        records.append({
            "content": conversation,
            "intent_level": cell(intent_column),
            "lead_id": cell(lead_column),
            "phone": cell(phone_column),
            "status": cell(status_column),
            "raw": raw,
        })
    if not records:
        raise ValueError("未在文件中找到对话内容，请确认表头包含「对话内容」且存在数据行。")
    if len(records) > MAX_ROWS:
        raise ValueError(f"通话记录条数超过限制（最多 {MAX_ROWS} 条），请分批上传。")
    return records

def store_upload(file_name: str, records: list[dict]) -> dict:
    """Insert one upload batch and its records; returns upload summary."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            "INSERT INTO conversation_uploads(file_name, row_count) VALUES (?, ?)",
            (file_name, len(records)),
        )
        upload_id = cursor.lastrowid
        connection.executemany(
            "INSERT INTO conversations(upload_id, row_number, content, intent_level, lead_id, phone, status, raw_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(upload_id, index, item["content"], item["intent_level"], item["lead_id"], item["phone"], item["status"],
              json.dumps(item.get("raw") or {}, ensure_ascii=False))
             for index, item in enumerate(records, start=1)],
        )
        row = connection.execute(
            "SELECT * FROM conversation_uploads WHERE id = ?", (upload_id,)
        ).fetchone()
        return dict(row)

def get_latest_upload():
    """Return the most recent upload with its records, or None."""
    with connect() as connection:
        upload = connection.execute(
            "SELECT * FROM conversation_uploads ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if upload is None:
            return None
        upload = dict(upload)
        upload["rows"] = [
            dict(row) for row in connection.execute(
                "SELECT row_number, content, intent_level, lead_id, phone FROM conversations "
                "WHERE upload_id = ? ORDER BY row_number ASC",
                (upload["id"],),
            )
        ]
        return upload
