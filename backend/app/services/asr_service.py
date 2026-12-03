"""ASR / 对话一致性风险检测 —— 完全独立于意向分析模块。

隔离原则：
- 独立 Prompt（prompts.prompt_type = 'asr_consistency'）
- 独立结果表（asr_batches / asr_results，字段均以 asr_ 前缀）
- 独立 LLM 调用（llm_service.analyze_asr）
- 本模块不读、不写意向分析结果；意向模块也不读本模块结果。
"""
import json
import logging
import re
import threading

from app.core.database import connect
from app.services import llm_service

logger = logging.getLogger(__name__)

_RISK_RESULTS = ("正常", "疑似异常-未影响", "疑似异常-已纠正", "疑似异常-已影响", "无法判断")
_BADCASE_RESULT = "疑似异常-已影响"
_SHORT_REPLY_RESULT = "无法判断-客户仅单字回应"  # 从"无法判断"里拆出的子类
_asr_lock = threading.Lock()

# 客户接了电话但只回了单字/语气词：LLM reason 通常会写"客户仅回应'嗯'""客户全程仅回复'喂'"等
_SHORT_REPLY_RE = re.compile(r"客户(仅|只|全程仅|全程只).{0,10}(回应|回复|说|答)")


def _is_short_customer_reason(reason: str) -> bool:
    """判断 LLM 给的 reason 是否属于'客户仅单字/语气词回应'这类值得人工扫一眼的情况。"""
    if not reason:
        return False
    if not _SHORT_REPLY_RE.search(reason):
        return False
    # reason 里必须出现引号包裹的短客户表达（1-4个字），否则可能是"客户未回应"
    quoted = re.findall(r"[“\"'](.{1,8})[”\"']", reason)
    if not quoted:
        return False
    # 过滤：如果客户说的是有意义的拒绝/表达（隐私、不需要、没空等），不算"仅单字"
    skip_words = ("隐私", "不需要", "没空", "忙", "别", "挂", "再见", "谢谢")
    for q in quoted:
        if any(w in q for w in skip_words):
            return False
    return True


class AsrError(Exception):
    pass


# ---------------------------------------------------------------------------
# 默认 ASR Prompt（按品牌预置；后续可在 DB 中改版本）
# ---------------------------------------------------------------------------
DEFAULT_ASR_SYSTEM = """你是一名专业的外呼对话一致性质检专家，负责检测 ASR（语音转写）文本中
"客户表达的关键信息 → 机器人理解 → 机器人后续行为"之间是否存在疑似不一致。

【重要前提】你只能看到 ASR 转写文本，看不到录音。因此你不能断言"ASR 一定识别错了"，
只能输出"疑似 ASR / 对话理解风险"。文本无法可靠还原客户真实表达时，输出"无法判断"并建议听录音。

【你要检查的关键实体】
优先：CITY 城市 / PROVINCE 省份 / DISTRICT 区县 / STORE 门店 / MODEL 车型 / INTENT 用户意图。
次级：TIME 时间 / PRICE 价格 / QUANTITY 数量 / OTHER_ENTITY 其他业务关键实体。

【判断步骤】
1. 找出客户明确表达的关键实体（城市、车型、门店、意图等）。
2. 检查机器人后续是否按客户说的去理解、复述、跟进。
3. 若不一致，向后通读整段对话：客户有没有纠正？机器人后来有没有理解正确？最终有没有按正确信息继续？

【最关键规则：以最终结果为准】
- 只要在后续任意轮次中，机器人最终理解成客户真正表达的信息，并按正确信息继续沟通：
  无论中间错过几轮、纠正几次，都判"疑似异常-已纠正"，is_badcase=false。
- 只有当错误理解一直没被纠正、机器人持续按错误信息交流或执行业务（推错城市门店、按错车型介绍、客户明显不满/挂断），
  才判"疑似异常-已影响"，is_badcase=true。

【不能机械比对关键词】
- 客户说"车型 A 和车型 B 都在看"，机器人主要聊车型 B → 正常。
- 客户说"之前在城市 A，现在人在城市 B"，机器人接"您目前在城市 B" → 正常。
- 客户主动改车型/换城市（"本来想看车型 A，现在看车型 B"）→ 正常。
要判断的是"机器人是否持续误解了客户明确表达的目标信息"，不是前后出现不同词就判错。

【五种结果定义】
- 正常：没有关键信息不一致，或不同表达在上下文里合理。
- 疑似异常-未影响：有疑似识别/理解错误，但机器人没持续用错、没造成明显影响。
  典型：机器人某一句把城市/车型说错了，但后续没有围绕错误信息做任何业务动作
  （没推错门店、没按错车型介绍、没有客户不满），对话正常结束。
- 疑似异常-已纠正：前面有疑似错误，客户重新说明或机器人后来理解正确，最终按正确信息继续。非 Badcase。
- 疑似异常-已影响：错误一直没纠正，机器人持续按错误信息交流或执行业务（持续复述错误城市并推错门店、按错车型持续介绍、客户明确纠正后仍坚持错误、客户明显不满或挂断），导致对话偏离、业务错误。Badcase。
  注意：仅仅"机器人某一句说错了"本身不算已影响；必须有"持续按错误信息进行业务行为"。
- 无法判断：仅凭文本无法可靠判断，需要人工听录音确认（need_audio_check=true）。

【输出要求】严格输出 JSON，不要 Markdown、不要额外解释：
{
  "risk_result": "正常/疑似异常-未影响/疑似异常-已纠正/疑似异常-已影响/无法判断",
  "is_badcase": false,
  "risk_type": "CITY/MODEL/STORE/INTENT/TIME/PRICE/QUANTITY/OTHER_ENTITY/NONE",
  "risk_entity": "具体出问题的信息，如 城市 A/城市 B、车型 A/车型 B",
  "customer_expression": "客户表达的关键内容",
  "robot_understanding": "机器人错误理解的内容；无错误则空字符串",
  "correction_occurred": false,
  "correction_description": "后续在哪一轮纠正、最终如何恢复正确理解；未纠正则空",
  "impact_occurred": false,
  "impact_description": "错误影响了什么；无影响则空",
  "need_audio_check": false,
  "reason": "最终判断依据"
}
注意：只有 risk_result="疑似异常-已影响" 时 is_badcase 才允许为 true。"""

DEFAULT_ASR_USER = """品牌：{{brand}}

【辅助信息】
意向车型（按表头名定位，仅供车型一致性参考，不要当成事实）：{{model_hint}}
通话小结（按表头名定位，仅供参考，不要当成事实）：{{summary_hint}}

【ASR 对话文本】
{{conversation}}

请按系统提示的步骤分析这段对话，并严格输出 JSON。"""


def _render(template: str, brand: str, conversation: str, model_hint: str, summary_hint: str) -> str:
    return (template
            .replace("{{brand}}", brand)
            .replace("{{model_hint}}", model_hint or "（未提供）")
            .replace("{{summary_hint}}", summary_hint or "（未提供）")
            .replace("{{conversation}}", conversation))


# ---------------------------------------------------------------------------
# Prompt 预置与获取
# ---------------------------------------------------------------------------
def ensure_asr_prompt(brand: str) -> dict:
    """品牌下没有启用中的 ASR Prompt 时，插入默认 V1.0。"""
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM prompts WHERE trim(brand)=? AND prompt_type='asr_consistency' AND status='enabled' "
            "ORDER BY id DESC LIMIT 1", (brand,)).fetchone()
        if row is not None:
            return dict(row)
        cursor = connection.execute(
            "INSERT INTO prompts(brand, name, version, system_prompt, user_prompt, status, prompt_type) "
            "VALUES (?, ?, ?, ?, ?, 'enabled', 'asr_consistency')",
            (brand, f"{brand}ASR一致性Prompt", "V1.0", DEFAULT_ASR_SYSTEM, DEFAULT_ASR_USER))
        return dict(connection.execute("SELECT * FROM prompts WHERE id=?", (cursor.lastrowid,)).fetchone())


# ---------------------------------------------------------------------------
# 批量分析
# ---------------------------------------------------------------------------
def start_asr_for_batch(analysis_batch_id: int) -> dict:
    """意向批次完成后调用：为该批次创建 ASR 批次并后台逐条分析。"""
    with connect() as connection:
        batch = connection.execute(
            "SELECT id, brand, upload_id, total_count FROM analysis_batches WHERE id=?",
            (analysis_batch_id,)).fetchone()
        if batch is None:
            raise AsrError("意向批次不存在。")
        existing = connection.execute(
            "SELECT * FROM asr_batches WHERE analysis_batch_id=? ORDER BY id DESC LIMIT 1",
            (analysis_batch_id,)).fetchone()
        if existing is not None and existing["status"] in ("processing", "pending"):
            return dict(existing)
        if existing is not None:
            return dict(existing)  # 已完成/失败的不重跑
        prompt = ensure_asr_prompt(batch["brand"])
        conversations = [dict(r) for r in connection.execute(
            "SELECT row_number, content, raw_json FROM conversations WHERE upload_id=? ORDER BY row_number",
            (batch["upload_id"],))]
        cursor = connection.execute(
            "INSERT INTO asr_batches(analysis_batch_id, brand, prompt_id, prompt_version, total_count) "
            "VALUES (?, ?, ?, ?, ?)",
            (analysis_batch_id, batch["brand"], prompt["id"], prompt["version"], len(conversations)))
        asr_batch_id = cursor.lastrowid
        connection.executemany(
            "INSERT INTO asr_results(asr_batch_id, row_number, asr_prompt_version) VALUES (?, ?, ?)",
            [(asr_batch_id, c["row_number"], prompt["version"]) for c in conversations])
    threading.Thread(target=_process_asr_batch, args=(asr_batch_id,), daemon=True).start()
    return get_asr_batch(analysis_batch_id)


def _model_hint_from_raw(raw_json: str) -> str:
    try:
        raw = json.loads(raw_json or "{}")
    except Exception:
        return ""
    for key, value in raw.items():
        if "意向车型" in str(key) or "车型" == str(key).strip():
            return str(value or "").strip()
    return ""


def _summary_hint_from_raw(raw_json: str) -> str:
    try:
        raw = json.loads(raw_json or "{}")
    except Exception:
        return ""
    for key, value in raw.items():
        if str(key).strip() in ("小结", "通话小结"):
            return str(value or "").strip()
    return ""


def _process_asr_batch(asr_batch_id: int):
    with _asr_lock:
        try:
            with connect() as connection:
                batch = dict(connection.execute(
                    "SELECT b.*, u.brand AS brand FROM asr_batches b "
                    "JOIN analysis_batches u ON u.id=b.analysis_batch_id WHERE b.id=?",
                    (asr_batch_id,)).fetchone())
                prompt = dict(connection.execute(
                    "SELECT * FROM prompts WHERE id=?", (batch["prompt_id"],)).fetchone())
                rows = [dict(r) for r in connection.execute(
                    "SELECT r.id, r.row_number, c.content, c.raw_json "
                    "FROM asr_results r JOIN conversations c ON c.upload_id=? AND c.row_number=r.row_number "
                    "WHERE r.asr_batch_id=? ORDER BY r.id",
                    (connection.execute(
                        "SELECT upload_id FROM analysis_batches WHERE id=?", (batch["analysis_batch_id"],)).fetchone()["upload_id"],
                     asr_batch_id))]
            success = 0
            error = 0
            for row in rows:
                try:
                    model_hint = _model_hint_from_raw(row["raw_json"])
                    summary_hint = _summary_hint_from_raw(row["raw_json"])
                    system_prompt = prompt["system_prompt"]
                    user_prompt = _render(prompt["user_prompt"], batch["brand"], row["content"], model_hint, summary_hint)
                    result = llm_service.analyze_asr(system_prompt, user_prompt)
                    result["status"] = "success"
                    _update_asr_result(row["id"], result)
                    success += 1
                except Exception as exc:
                    logger.warning("ASR row %s failed: %s", row["id"], exc)
                    _update_asr_result(row["id"], {"status": "error", "error_message": str(exc)[:2000]})
                    error += 1
                _update_asr_counts(asr_batch_id, success, error)
            with connect() as connection:
                connection.execute("UPDATE asr_batches SET status='done' WHERE id=?", (asr_batch_id,))
        except Exception:
            logger.exception("ASR batch %s crashed", asr_batch_id)
            try:
                with connect() as connection:
                    connection.execute("UPDATE asr_batches SET status='error' WHERE id=?", (asr_batch_id,))
            except Exception:
                pass


def _update_asr_result(result_id: int, fields: dict):
    assignments = ", ".join(f"{k}=?" for k in fields)
    with connect() as connection:
        connection.execute(f"UPDATE asr_results SET {assignments} WHERE id=?", (*fields.values(), result_id))


def _update_asr_counts(asr_batch_id: int, success: int, error: int):
    with connect() as connection:
        connection.execute(
            "UPDATE asr_batches SET success_count=?, error_count=? WHERE id=?",
            (success, error, asr_batch_id))


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def get_asr_batch(analysis_batch_id: int) -> dict | None:
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM asr_batches WHERE analysis_batch_id=? ORDER BY id DESC LIMIT 1",
            (analysis_batch_id,)).fetchone()
        return dict(row) if row else None


def get_asr_results(analysis_batch_id: int, only_abnormal: bool = False,
                    badcase_only: bool = False, risk_type: str = "",
                    risk_result: str = "") -> list[dict]:
    with connect() as connection:
        batch = connection.execute(
            "SELECT * FROM asr_batches WHERE analysis_batch_id=? ORDER BY id DESC LIMIT 1",
            (analysis_batch_id,)).fetchone()
        if batch is None:
            return []
        rows = [dict(r) for r in connection.execute(
            """SELECT r.*, c.lead_id, c.phone, c.content AS conversation
               FROM asr_results r
               JOIN conversations c ON c.upload_id = (SELECT upload_id FROM analysis_batches WHERE id=?)
                AND c.row_number = r.row_number
               WHERE r.asr_batch_id=? ORDER BY r.row_number""",
            (analysis_batch_id, batch["id"]))]
    abnormal = {"疑似异常-未影响", "疑似异常-已纠正", "疑似异常-已影响"}
    out = []
    for row in rows:
        if row["status"] != "success":
            out.append(row)
            continue
        result = row["asr_risk_result"]
        # "无法判断"里再细分：客户接了但只回单字/语气词 → 单独标记；其余跳过
        if result == "无法判断":
            if _is_short_customer_reason(row.get("asr_reason") or ""):
                row["asr_risk_result"] = _SHORT_REPLY_RESULT
                result = _SHORT_REPLY_RESULT
            else:
                continue
        # 前端指定了具体风险结果 → 精确匹配
        if risk_result:
            if result != risk_result:
                continue
        else:
            if badcase_only and not row["asr_is_badcase"]:
                continue
            if only_abnormal and result not in abnormal:
                continue
        if risk_type and row["asr_risk_type"] != risk_type:
            continue
        out.append(row)
    return out


def summarize_asr(analysis_batch_id: int) -> dict:
    with connect() as connection:
        batch = connection.execute(
            "SELECT * FROM asr_batches WHERE analysis_batch_id=? ORDER BY id DESC LIMIT 1",
            (analysis_batch_id,)).fetchone()
        if batch is None:
            return {"total": 0}
        counts = dict(connection.execute(
            "SELECT asr_risk_result, COUNT(*) FROM asr_results WHERE asr_batch_id=? AND status='success' GROUP BY asr_risk_result",
            (batch["id"],)).fetchall())
        # 遍历无法判断的 reason，拆出"客户仅单字回应"子类
        no_answer_rows = connection.execute(
            "SELECT asr_reason FROM asr_results WHERE asr_batch_id=? AND status='success' AND asr_risk_result='无法判断'",
            (batch["id"],)).fetchall()
    short_reply = sum(1 for r in no_answer_rows if _is_short_customer_reason(r["asr_reason"] or ""))
    other_no_answer = counts.get("无法判断", 0) - short_reply
    return {
        "total": batch["total_count"],
        "success": batch["success_count"],
        "error": batch["error_count"],
        "status": batch["status"],
        "正常": counts.get("正常", 0),
        "疑似异常-未影响": counts.get("疑似异常-未影响", 0),
        "疑似异常-已纠正": counts.get("疑似异常-已纠正", 0),
        "疑似异常-已影响": counts.get("疑似异常-已影响", 0),
        "无法判断-客户仅单字回应": short_reply,
        "无法判断-其他": other_no_answer,
    }


# ---------------------------------------------------------------------------
# 导出（独立 ASR Excel，不影响意向导出）
# ---------------------------------------------------------------------------
def build_asr_export_xlsx(analysis_batch_id: int) -> tuple[object, str]:
    from io import BytesIO
    from openpyxl import Workbook
    rows = get_asr_results(analysis_batch_id, only_abnormal=True)
    headers = ["线索ID", "手机号", "风险结果", "是否Badcase", "风险类型", "关键实体",
               "客户表达", "机器人理解", "判断依据", "对话内容"]
    buffer = BytesIO()
    wb = Workbook()
    ws = wb.active
    ws.title = "ASR风险检测"
    ws.append(headers)
    for row in rows:
        ws.append([
            row.get("lead_id") or "", row.get("phone") or "",
            row.get("asr_risk_result") or "",
            "是" if row.get("asr_is_badcase") else "否",
            row.get("asr_risk_type") or "", row.get("asr_risk_entity") or "",
            row.get("asr_customer_expression") or "", row.get("asr_robot_understanding") or "",
            row.get("asr_reason") or "",
            row.get("conversation") or "",
        ])
    wb.save(buffer)
    buffer.seek(0)
    with connect() as connection:
        brand = connection.execute(
            "SELECT brand FROM analysis_batches WHERE id=?", (analysis_batch_id,)).fetchone()
    file_name = f"ASR风险检测_{brand['brand']}_{analysis_batch_id}.xlsx" if brand else "ASR风险检测.xlsx"
    return buffer, file_name
