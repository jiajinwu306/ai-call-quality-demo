"""AI analysis engine.

Flow per batch: pick a brand -> its quality rule + enabled prompt -> render
{{brand}} / {{quality_rule}} / {{conversation}} -> call the LLM -> parse JSON ->
store per-row results. A failing row never aborts the batch: its reason is
recorded and processing continues.
"""
import json
import logging
import threading

from app.core.database import connect
from app.services import llm_service, prompt_service, rules
from app.services.brand_config import get_brand_config

logger = logging.getLogger(__name__)

class AnalysisError(Exception):
    pass

class UploadNotFound(AnalysisError):
    pass

class PromptNotReady(AnalysisError):
    pass

class ApiNotConfigured(AnalysisError):
    pass

_batch_lock = threading.Lock()

def quality_rule_text(rule: dict) -> str:
    parts = []
    if (rule.get("validity_rules") or "").strip():
        parts.append("【有效性判断标准】\n" + rule["validity_rules"].strip())
    if (rule.get("intent_rules") or "").strip():
        parts.append("【意向等级判断标准】\n" + rule["intent_rules"].strip())
    return "\n\n".join(parts)

_VALIDITY_BY_INTENT = {"高意向": "有效", "有意向": "有效", "无意向": "无效", "意向待定": "待定"}

def _keep_original(status: str, desc: str, original: str) -> dict:
    original = (original or "").strip()
    if original:
        return {
            "validity": _VALIDITY_BY_INTENT.get(original, ""),
            "validity_reason": f"通话状态为「{status}」，{desc}，按规则保持原判为「{original}」。",
            "intent_level": original,
            "intent_reason": f"通话状态为「{status}」，{desc}，按规则保持原判为「{original}」。",
        }
    return {
        "validity": "",
        "validity_reason": f"通话状态为「{status}」，{desc}，原判为空，按规则保持。",
        "intent_level": "",
        "intent_reason": f"通话状态为「{status}」，{desc}，原判为空，按规则保持。",
    }

def _downgrade_or_keep(status: str, desc: str, original: str) -> dict:
    original = (original or "").strip()
    if original in ("高意向", "有意向"):
        return {
            "validity": "待定",
            "validity_reason": f"通话状态为「{status}」，{desc}，原判「{original}」缺乏有效沟通支撑，按规则改判为「意向待定」。",
            "intent_level": "意向待定",
            "intent_reason": f"通话状态为「{status}」，{desc}，原判「{original}」缺乏有效沟通支撑，按规则改判为「意向待定」。",
        }
    return _keep_original(status, desc, original)

_HIGH_INTENT_NEGATION_WORDS = [
    "未明确确认到店时间", "未明确承诺到店时间", "未确认到店时间", "未承诺到店时间",
    "没有明确确认到店时间", "没有明确承诺到店时间", "未能确认到店时间",
    "不满足高意向", "不能判高意向", "无法判高意向", "不符合高意向",
    "最高只能判为有意向", "最高判为有意向", "只能判为有意向", "最高只能判为“有意向”",
    "未确认具体到店时间", "未承诺具体到店时间", "未明确到店时间",
    "到时候过去", "到时候有空", "有空过去看", "有空再过去", "仅表示有空",
]

_INTENT_NEGATION_WORDS = {
    "location": [
        "未确认所在地", "未明确所在地", "所在地未确认", "未确认客户所在地", "未确认所在城市",
        "未明确所在城市", "未确认在哪个城市", "未确认城市", "未明确城市", "没有确认所在地",
        "未能确认所在地", "未确认具体所在地", "未明确具体所在地", "未确认所在地区",
        "未明确说出城市", "未明确告知城市", "未说出具体城市", "未告知具体城市",
        "未明确说出具体城市", "未说出城市名", "未明确城市名",
    ],
    "model": [
        "未确认车型", "未明确车型", "未确认意向车型", "未明确意向车型", "未提及车型",
        "未确认具体车型", "未明确具体车型",
    ],
    "intent": [
        "无购车意向", "没有购车意向", "未表达购车意向", "未表达明确购车意向", "未确认购车意向",
        "未表现出购车意向", "未提及购车意向", "未确认有购车意向", "没有明确购车意向",
    ],
}

def fix_inconsistent_intent(llm_result: dict) -> dict:
    """LLM 判定“有意向”但其判断依据否定了所在地/车型/购车意向时，降级为“意向待定”。

    默认意向规则要求“有意向”同时满足：有购车意向 + 明确意向车型 + 确认所在地。
    当理由中已写明“未确认所在地”“未确认车型”“未表达购车意向”等时，
    intent_level 仍填“有意向”属于模型自相矛盾，按判断依据修正为“意向待定”。
    """
    if (llm_result.get("intent_level") or "").strip() != "有意向":
        return llm_result
    reason = (llm_result.get("intent_reason") or "") + (llm_result.get("validity_reason") or "")
    for group, words in _INTENT_NEGATION_WORDS.items():
        for word in words:
            if word in reason:
                llm_result["intent_level"] = "意向待定"
                llm_result["validity"] = "待定"
                suffix = "（注意：判断依据明确客户未满足“有意向”的全部要素（购车意向/车型/所在地），已将判定由“有意向”修正为“意向待定”）"
                llm_result["intent_reason"] = (llm_result.get("intent_reason") or "") + suffix
                return llm_result
    return llm_result

def fix_validity_by_intent(llm_result: dict) -> dict:
    """按意向等级强制校正有效性，消除 LLM 输出内部不一致。

    品牌口径：高意向/有意向→有效，无意向→无效，意向待定→待定。
    """
    intent = (llm_result.get("intent_level") or "").strip()
    mapped = _VALIDITY_BY_INTENT.get(intent)
    if mapped:
        llm_result["validity"] = mapped
    return llm_result


def fix_reject_but_valid_lead(llm_result: dict) -> dict:
    """AI 判"无意向"，但客户已明确具体车型 + 确认城市，只是最后一句拒绝/敷衍才
    落到无意向的——这类真实沟通过的线索，有效性由"无效"修正为"有效"
    （意向等级仍保持"无意向"，不改动）。
    """
    if (llm_result.get("intent_level") or "").strip() != "无意向":
        return llm_result
    reason = (llm_result.get("intent_reason") or "") + (llm_result.get("validity_reason") or "")
    has_model = any(m in reason for m in _MODEL_NAMES) and not any(w in reason for w in _MODEL_NEG_WORDS)
    has_loc = any(c in reason for c in _CITY_NAMES) and not any(n in reason for n in _LOC_STRONG_NEG)
    if has_model and has_loc:
        llm_result["validity"] = "有效"
        suffix = "（修正：客户已明确意向车型与所在城市，虽最终表示无意向，仍属有效沟通线索，有效性由无效修正为有效）"
        llm_result["intent_reason"] = (llm_result.get("intent_reason") or "") + suffix
        llm_result["validity_reason"] = (llm_result.get("validity_reason") or "") + suffix
    return llm_result

_INTENT_YES_WORDS = [
    "有购车意向", "有购车打算", "想买", "要买", "打算买", "想了解", "想入手", "准备入手",
    "询问价格", "询问优惠", "询问配置", "询问现车", "问现车", "问价格", "问优惠", "对比竞品",
    "还在看", "还在关注", "在看", "购车意向", "想购车", "打算购车", "考虑购买",
]
_INTENT_MODEL_WORDS = [
    "明确意向车型", "明确车型", "意向车型为", "确认意向车型", "确认车型", "明确关注",
    "豪华版", "尊贵版", "舒适版", "中配", "高配", "低配", "都市版",
]
_INTENT_LOC_WORDS = [
    "确认所在地", "所在地为", "确认所在", "确认位于", "确认在", "确认在城市 A",
    "确认了所在地",
]
_INTENT_ELEMENT_NEG = [
    "未确认所在地", "未明确确认所在地", "未明确所在地", "没有确认所在地",
    "未确认所在城市", "未明确所在城市", "未告知所在地", "没有说所在地",
    "未提供所在地", "未提供具体城市", "未明确说出城市", "未明确告知城市",
    "未说出具体城市", "未告知具体城市", "未说出城市名", "未明确城市名",
    "所在地未确认", "未明确回答城市", "未明确回答所在城市", "未明确回答城市或区县",
    "未回答城市", "未告知城市", "没有回答城市", "未确认客户所在城市",
    "客户均未明确回答", "未明确回答", "未回答具体城市", "未确认车型", "未明确车型",
    "未确认意向车型", "未明确意向车型",
    "未表达购车意向", "未明确表达购车意向", "未明确购车意向", "没有明确购车意向",
    "购车意向不明确", "购车意向不确定",
]

# 车型/所在地"否定表述"：出现则视为对应要素未确认（子串防误匹配）
_MODEL_NEG_WORDS = [
    "未确认车型", "未明确车型", "未确认意向车型", "未明确意向车型", "未提及车型",
    "未确认具体车型", "未明确具体车型",
]
_LOC_NEG_WORDS = [
    "未确认所在地", "未明确确认所在地", "未明确所在地", "没有确认所在地",
    "未确认所在城市", "未明确所在城市", "未告知所在地", "没有说所在地",
    "未提供所在地", "未提供具体城市", "未明确说出城市", "未明确告知城市",
    "未说出具体城市", "未告知具体城市", "未说出城市名", "未明确城市名",
    "所在地未确认", "未明确回答城市", "未明确回答所在城市", "未明确回答城市或区县",
    "未回答城市", "未告知城市", "没有回答城市", "未确认客户所在城市",
    "客户均未明确回答", "未明确回答", "未回答具体城市", "未确认在哪个城市",
    "未明确在哪个城市", "未确认城市", "未明确城市",
    "未提及任何所在地", "未提及所在地", "不符合确认所在地", "全程未提及",
    "未提及任何城市", "未说任何城市", "不符合确认",
]

# 客户询问具体车型价格/优惠/落地价 = 默认就是这辆车（问价即认车，车型明确）
_ASK_PRICE_WORDS = [
    "询问价格", "询问优惠", "询问配置", "询问落地价", "询问了价格", "询问了优惠",
    "询问了落地价", "问价格", "问优惠", "问落地价", "问配置", "包牌包税", "询问现车",
]
# 强拒绝/搁置表达：出现则不可提升为有意向
_STRONG_REFUSAL_WORDS = [
    "明确拒绝", "明确表示不考虑", "明确表示不需要", "明确表示不买", "明确不买",
    "不考虑", "不需要", "不打算", "没兴趣", "不感兴趣", "已购车", "不买了",
    "算了不", "别联系", "不要联系", "不考虑购买", "不看了", "不想买",
    "暂时不需要", "暂时不买", "不着急", "无购车意向", "没有购车意向",
    "明确表示不要", "明确拒绝购买",
]

# 语义级判断（应对 LLM 措辞差异）：意向车型名 + 询价/了解类词 = 问价即认车
_MODEL_NAMES = ["车型 A", "车型 B", "车型 C"]
_ASK_TERMS = ["价格", "优惠", "落地", "配置", "包牌", "报价", "现车", "补贴", "分期", "预算", "多少钱", "了解一下"]
# 示例城市/区县名：出现即客户说了所在地
_CITY_NAMES = ["城市 A", "城市 B", "城市 C", "区县 A", "区县 B"]
# 城市强否定：出现则视为所在地未确认（即使提到地名）
_LOC_STRONG_NEG = [
    "未说出城市", "未回答城市", "未告知城市", "没有回答城市", "未提供城市",
    "未说城市", "未提城市", "未明确说出城市", "未明确告知城市", "未告知具体城市",
    "未说出具体城市", "未明确城市名", "未确认客户所在城市", "未确认所在城市",
    "未明确所在城市", "未确认具体城市", "未明确具体城市", "未回答具体城市",
    "未明确回答城市", "未明确回答所在城市", "未明确回答城市或区县",
    "未确认在哪个城市", "未明确在哪个城市", "未确认城市", "未明确城市",
]

def fix_underjudged_intent(llm_result: dict) -> dict:
    """LLM 判定“意向待定”但其判断依据已写明三要素齐全时，提升为“有意向”。

    默认规则下“有意向”= 有购车意向 + 明确意向车型 + 确认所在地，三要素齐即为有意向；
    到店时间只用于区分“高意向”。模型常因客户“未承诺到店时间/仅表示先看看”等
    把本应“有意向”的记录误判为“意向待定”。当依据中已出现三要素的肯定表述、
    否定内容只涉及到店时间（不涉及三要素本身）时，按判断依据修正为“有意向”。

    注意：判断依据明确否定三要素（如“未确认所在地/未明确确认所在地/未提供具体
    城市”）时不得提升，除非依据同时引用了客户明确说出的地点原话（如“客户说
    ‘在区县 A’”），区县级地点即确认所在地。
    """
    if (llm_result.get("intent_level") or "").strip() != "意向待定":
        return llm_result
    reason = (llm_result.get("intent_reason") or "") + (llm_result.get("validity_reason") or "")
    has_yes = any(w in reason for w in _INTENT_YES_WORDS)
    has_model = any(w in reason for w in _INTENT_MODEL_WORDS) and not any(w in reason for w in _MODEL_NEG_WORDS)
    has_loc = any(w in reason for w in _INTENT_LOC_WORDS) and not any(w in reason for w in _LOC_NEG_WORDS)
    # 判断依据引用了客户明确说出的地点原话（如“客户说‘在区县 A’”“客户说在区县 B”）
    quoted_loc = ("客户说'在" in reason) or ("客户回复'在" in reason) or ("客户表示'在" in reason) \
        or ("客户说在" in reason) or ("客户回复在" in reason)
    neg_element = any(w in reason for w in _INTENT_ELEMENT_NEG)
    if neg_element and not quoted_loc:
        # 例外：客户已询问具体车型价格/优惠/落地价（问价即认车，视为明确意向车型）
        # 并确认所在地、无强拒绝表达时，"未明确意向车型/未明确表达购车意向"类
        # 否定不成立，仍满足"有意向"三要素，提升为"有意向"。
        has_ask = any(w in reason for w in _ASK_PRICE_WORDS) or (
            any(m in reason for m in _MODEL_NAMES) and any(t in reason for t in _ASK_TERMS)
        )
        has_loc_semantic = any(c in reason for c in _CITY_NAMES) and not any(n in reason for n in _LOC_STRONG_NEG)
        strong_refusal = any(w in reason for w in _STRONG_REFUSAL_WORDS)
        if has_ask and (has_loc or has_loc_semantic) and not strong_refusal:
            llm_result["intent_level"] = "有意向"
            suffix = "（修正：判断依据已明确客户询问具体车型价格/优惠/落地价并确认所在地（问价即认车，视为明确意向车型），满足“有意向”三要素；已将判定由“意向待定”修正为“有意向”）"
            llm_result["intent_reason"] = (llm_result.get("intent_reason") or "") + suffix
            return llm_result
        # 依据明确否定三要素（且没有引用客户说出的地点）→ 不提升
        return llm_result
    if quoted_loc:
        # AI 引用了客户说的地点却仍写“未确认所在地”→ 该否定无效（区县级地点即确认所在地）
        has_loc = True
        neg_element = False
    if has_yes and has_model and has_loc and not neg_element:
        llm_result["intent_level"] = "有意向"
        suffix = "（修正：判断依据已明确客户满足“有意向”三要素（有购车意向+明确意向车型+确认所在地）；到店时间仅影响“高意向”，已将判定由“意向待定”修正为“有意向”）"
        llm_result["intent_reason"] = (llm_result.get("intent_reason") or "") + suffix
    return llm_result

_HIGH_INTENT_UPGRADE_WORDS = [
    "过几天去看", "过两天去看", "这两天去看", "这几天去看", "近期去看",
    "过几天过去看看", "过几天去看看", "过几天就到店", "过几天就去看",
    "这几天过去看看", "这几天过去看", "可能这几天", "过几天我", "过几天就",
    "过两天过去看看", "这两天过去看看", "近期过去看看", "近期去看看",
]

def fix_underjudged_high_intent(llm_result: dict) -> dict:
    """LLM 判定“有意向”但其判断依据已写明客户主动表达相对到店时间时，提升为“高意向”。

    客户主动说“过几天/过两天/这几天/近期去店里看看（看车）”即视为明确确认到店时间，
    可判高意向（即使带“可能/应该”等不确定语气）。模型常把这类表述当作
    “未明确承诺具体到店时间”而降为有意向，与规则不符，按判断依据修正。
    """
    if (llm_result.get("intent_level") or "").strip() != "有意向":
        return llm_result
    reason = (llm_result.get("intent_reason") or "") + (llm_result.get("validity_reason") or "")
    for word in _HIGH_INTENT_UPGRADE_WORDS:
        if word in reason:
            llm_result["intent_level"] = "高意向"
            llm_result["validity"] = "有效"
            suffix = "（修正：判断依据已明确客户主动表达了相对到店时间（如“过几天去看看”），符合高意向对到店时间的要求，已将判定由“有意向”修正为“高意向”）"
            llm_result["intent_reason"] = (llm_result.get("intent_reason") or "") + suffix
            return llm_result
    return llm_result

def fix_inconsistent_high_intent(llm_result: dict) -> dict:
    """LLM 判定“高意向”但其判断依据明确否定到店时间确认时，降级为“有意向”。

    高意向要求客户明确确认到店时间；当理由中已写明“未明确确认/承诺到店时间”
    “不满足高意向条件”等时，intent_level 仍填“高意向”属于模型自相矛盾，
    按判断依据修正为“有意向”（有效性仍为有效）。
    """
    if (llm_result.get("intent_level") or "").strip() != "高意向":
        return llm_result
    reason = (llm_result.get("intent_reason") or "") + (llm_result.get("validity_reason") or "")
    for word in _HIGH_INTENT_NEGATION_WORDS:
        if word in reason:
            llm_result["intent_level"] = "有意向"
            llm_result["validity"] = "有效"
            suffix = "（注意：判断依据明确客户未确认到店时间，已将判定由“高意向”修正为“有意向”）"
            llm_result["intent_reason"] = (llm_result.get("intent_reason") or "") + suffix
            return llm_result
    return llm_result

def fix_misjudged_not_connected(status: str, original: str, llm_result: dict) -> dict:
    """LLM 把已接通的通话误判为“通话未接通”时，改为保持原判。

    客户口音或线路信号问题会让 ASR 转写难以识别，模型看到转写异常后容易套用
    “未接通→无效”规则，这与通话状态列的“已接通”矛盾。此类记录按规则统一保持原判
    （原判为高意向/有意向时改判意向待定）。
    """
    if not (status or "").strip().startswith("已接通"):
        return llm_result
    intent = (llm_result.get("intent_level") or "").strip()
    validity = (llm_result.get("validity") or "").strip()
    reason = (llm_result.get("intent_reason") or "") + (llm_result.get("validity_reason") or "")
    if intent == "无意向" and validity == "无效" and ("未接通" in reason or "无法获取购车意向" in reason):
        return _downgrade_or_keep(status, "客户语音难以识别（口音/信号/转写异常），但通话已接通", original)
    return llm_result

def special_case_result(status: str, conversation: str, original: str) -> dict | None:
    """Deterministic judgment for call-status special cases.

    These are decided by the 通话状态 column instead of the LLM, because the
    transcripts are not reliable enough for an LLM to tell them apart:
    - 已接通-语音留言：客户未接听留言 → 无效/无意向
    - 已接通-语音助手：语音助手应答 → 保持原判
    - 已接通-沟通小于等于2轮 / 已接通-接通后挂断：沟通极少 → 保持原判，
      原判为高意向/有意向时改判意向待定
    - 已接通但客户全程未开口 → 保持原判，原判为高意向/有意向时改判意向待定
    Returns None when the row should go through the normal LLM path.
    """
    status = (status or "").strip()
    original = (original or "").strip()

    if status == "已接通-语音留言":
        return {
            "validity": "无效",
            "validity_reason": "通话状态为「已接通-语音留言」，客户未接听留言，无有效沟通，按规则判为无效。",
            "intent_level": "无意向",
            "intent_reason": "通话状态为「已接通-语音留言」，客户未接听留言，无有效沟通，按规则判为无意向。",
        }
    if status == "已接通-语音助手":
        return _keep_original(status, "属于语音助手/录音应答，非真人有效沟通", original)
    if status == "已接通-沟通小于等于2轮":
        return _downgrade_or_keep(status, "沟通内容极少", original)
    if status == "已接通-接通后挂断":
        return _downgrade_or_keep(status, "客户接通后即挂断，无实质沟通", original)
    if status == "已接通" and "客户:" not in (conversation or "") and "客户：" not in (conversation or ""):
        return _downgrade_or_keep(status, "客户全程未开口", original)
    return None

def render_prompt(template: str, brand: str, rule_text: str, conversation: str, original_intent_level: str = "", call_status: str = "") -> str:
    return (template
            .replace("{{brand}}", brand)
            .replace("{{quality_rule}}", rule_text)
            .replace("{{conversation}}", conversation)
            .replace("{{original_intent_level}}", (original_intent_level or "").strip() or "（空）")
            .replace("{{call_status}}", (call_status or "").strip() or "（未提供）"))

def get_options() -> dict:
    with connect() as connection:
        brands = [dict(row) for row in connection.execute(
            "SELECT name, enable_validity, export_fields FROM quality_rules ORDER BY name COLLATE NOCASE"
        )]
    prompts = {prompt["brand"].lower(): prompt for prompt in prompt_service.list_prompts()}
    result = []
    for brand in brands:
        prompt = prompts.get(brand["name"].lower())
        export_fields = []
        if (brand.get("export_fields") or "").strip():
            try:
                export_fields = json.loads(brand["export_fields"])
            except Exception:
                export_fields = []
        result.append({
            "brand": brand["name"],
            "prompt_name": prompt["name"] if prompt else "",
            "prompt_version": prompt["version"] if prompt else "",
            "prompt_ready": bool(prompt and prompt["status"] == "enabled"),
            "enable_validity": bool(brand.get("enable_validity")),
            "export_fields": export_fields,
        })
    return {
        "llm_configured": llm_service.configured(),
        "llm_model": llm_service.model_name(),
        "brands": result,
    }

def start_analysis(upload_id: int, brand: str) -> dict:
    with connect() as connection:
        upload = connection.execute(
            "SELECT id FROM conversation_uploads WHERE id = ?", (upload_id,)
        ).fetchone()
        if upload is None:
            raise UploadNotFound("上传的数据不存在，请先上传 Excel 文件。")
        conversations = [
            dict(row) for row in connection.execute(
                "SELECT row_number, content FROM conversations WHERE upload_id = ? ORDER BY row_number",
                (upload_id,),
            )
        ]
    if not conversations:
        raise UploadNotFound("该上传没有可分析的对话记录。")
    rule = rules.get_rule_by_brand(brand)
    prompt = prompt_service.get_enabled_prompt(brand)
    if prompt is None:
        raise PromptNotReady()
    if not llm_service.configured():
        raise ApiNotConfigured("未配置 LLM API：请在环境变量中设置 LLM_API_BASE、LLM_API_KEY、LLM_MODEL 后重启服务。")
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            "INSERT INTO analysis_batches(brand, prompt_id, prompt_version, quality_rule_id, upload_id, total_count) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (brand, prompt["id"], prompt["version"], rule["id"], upload_id, len(conversations)),
        )
        batch_id = cursor.lastrowid
        connection.executemany(
            "INSERT INTO analysis_results(batch_id, row_number, conversation, prompt_version) VALUES (?, ?, ?, ?)",
            [(batch_id, item["row_number"], item["content"], prompt["version"]) for item in conversations],
        )
    threading.Thread(target=_process_batch, args=(batch_id,), daemon=True).start()
    return get_batch(batch_id)

def get_batch(batch_id: int) -> dict:
    with connect() as connection:
        row = connection.execute("SELECT * FROM analysis_batches WHERE id = ?", (batch_id,)).fetchone()
    if row is None:
        raise AnalysisError(f"分析任务不存在（ID {batch_id}）。")
    return dict(row)

def list_batches() -> list[dict]:
    with connect() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT * FROM analysis_batches ORDER BY id DESC"
        )]

def get_results(batch_id: int, only_mismatch: bool = False) -> list[dict]:
    """Return per-row results, joined with the original lead/phone/intent.

    With only_mismatch=True, keep only rows needing review:
    - 原意向等级为空的记录不理会（排除）；
    - 品牌配置 exclude_no_intent=True 时，涉及"无意向"的记录不理会；
    - 品牌配置 exclude_marked_phones=True 时，已标记 Badcase 的手机号不参与复核；
    - 其余保留：分析失败的行，以及成功行中 AI 意向等级与原判断不一致的行。
    """
    with connect() as connection:
        batch = connection.execute(
            "SELECT id, upload_id, brand FROM analysis_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        if batch is None:
            raise AnalysisError(f"分析任务不存在（ID {batch_id}）。")
        results = [dict(row) for row in connection.execute(
            """SELECT r.*, c.lead_id, c.phone, c.intent_level AS original_intent_level
               FROM analysis_results r
               LEFT JOIN conversations c ON c.upload_id = ? AND c.row_number = r.row_number
               WHERE r.batch_id = ? ORDER BY r.row_number""",
            (batch["upload_id"], batch_id),
        )]
    if not only_mismatch:
        return results
    # 已标记 Badcase 的手机号（AI 判定错误已人工处理）不再参与复核输出
    marked_phones = set()
    with connect() as mc:
        for mr in mc.execute(
            """SELECT DISTINCT c.phone FROM badcases b
               JOIN analysis_batches b2 ON b2.id = b.batch_id
               JOIN conversations c ON c.upload_id = b2.upload_id AND c.row_number = b.row_number
               WHERE c.phone IS NOT NULL AND c.phone != ''"""
        ):
            marked_phones.add(mr["phone"])
    brand_config = get_brand_config(batch["brand"])
    exclude_no_intent = brand_config["exclude_no_intent"]
    exclude_marked_phones = brand_config["exclude_marked_phones"]
    filtered = []
    for row in results:
        original = (row.get("original_intent_level") or "").strip()
        ai = (row.get("intent_level") or "").strip()
        validity = (row.get("validity") or "").strip()
        if not original:
            continue  # 原判断为空 → 不理会
        # 排除无意向的品牌：AI 判无意向但被修正为有效的线索仍保留
        reject_but_valid = exclude_no_intent and ai == "无意向" and validity == "有效"
        if exclude_no_intent and not reject_but_valid and (original == "无意向" or ai == "无意向"):
            continue
        if exclude_marked_phones and (row.get("phone") or "") in marked_phones:
            continue  # 已标记 Badcase 的手机号不再参与复核
        if row["status"] == "error":
            filtered.append(row)
            continue
        if not ai:
            continue  # AI 未返回有效意向等级 → 不算 mismatch，不参与复核
        if original != ai or reject_but_valid:
            filtered.append(row)
    return filtered

def _update_result(result_id: int, fields: dict):
    assignments = ", ".join(f"{key} = ?" for key in fields)
    with connect() as connection:
        connection.execute(f"UPDATE analysis_results SET {assignments} WHERE id = ?", (*fields.values(), result_id))

def _update_batch_counts(batch_id: int, success: int, error: int):
    with connect() as connection:
        connection.execute(
            "UPDATE analysis_batches SET success_count = ?, error_count = ? WHERE id = ?",
            (success, error, batch_id),
        )

def _process_batch(batch_id: int):
    with _batch_lock:
        try:
            batch = get_batch(batch_id)
            rule = rules.get_rule(batch["quality_rule_id"])
            prompt = prompt_service.get_prompt(batch["prompt_id"])
            rule_text = quality_rule_text(rule)
            with connect() as connection:
                results = [dict(row) for row in connection.execute(
                    """SELECT r.id, r.row_number, r.conversation, c.intent_level AS original_intent_level,
                              c.status AS call_status
                       FROM analysis_results r
                       LEFT JOIN conversations c ON c.upload_id = ? AND c.row_number = r.row_number
                       WHERE r.batch_id = ? ORDER BY r.id""",
                    (batch["upload_id"], batch_id),
                )]
            success = 0
            error = 0
            for result in results:
                try:
                    special = special_case_result(result.get("call_status") or "", result["conversation"], result.get("original_intent_level") or "")
                    if special is not None:
                        _update_result(result["id"], {**special, "status": "success"})
                        success += 1
                        continue
                    _update_result(result["id"], {"status": "processing"})
                    call_status = result.get("call_status") or ""
                    system_prompt = render_prompt(prompt["system_prompt"], batch["brand"], rule_text, result["conversation"], result["original_intent_level"], call_status)
                    user_prompt = render_prompt(prompt["user_prompt"], batch["brand"], rule_text, result["conversation"], result["original_intent_level"], call_status)
                    output = llm_service.analyze_conversation(system_prompt, user_prompt)
                    output = fix_misjudged_not_connected(call_status, result.get("original_intent_level") or "", output)
                    output = fix_inconsistent_high_intent(output)
                    output = fix_inconsistent_intent(output)
                    output = fix_underjudged_intent(output)
                    output = fix_underjudged_high_intent(output)
                    output = fix_validity_by_intent(output)
                    output = fix_reject_but_valid_lead(output)
                    _update_result(result["id"], {**output, "status": "success"})
                    success += 1
                except Exception as error_item:
                    logger.warning("Row %s of batch %s failed: %s", result["id"], batch_id, error_item)
                    _update_result(result["id"], {"status": "error", "error_message": str(error_item)[:2000]})
                    error += 1
                _update_batch_counts(batch_id, success, error)
            with connect() as connection:
                connection.execute(
                    "UPDATE analysis_batches SET status = 'done', success_count = ?, error_count = ? WHERE id = ?",
                    (success, error, batch_id),
                )
            # 意向批次完成后自动启动 ASR 一致性检测（独立模块，失败不影响意向结果）
            try:
                from app.services import asr_service
                asr_service.start_asr_for_batch(batch_id)
            except Exception:
                logger.exception("Auto-start ASR for batch %s failed", batch_id)
        except Exception as error:
            logger.exception("Batch %s processing crashed", batch_id)
            with connect() as connection:
                connection.execute(
                    "UPDATE analysis_batches SET status = 'done', error_count = "
                    "(SELECT COUNT(*) FROM analysis_results WHERE batch_id = ? AND status = 'error') "
                    "WHERE id = ?", (batch_id, batch_id),
                )

def recover_interrupted():
    """Mark batches stuck mid-flight after a server restart as done with errors."""
    with connect() as connection:
        batches = connection.execute(
            "SELECT id FROM analysis_batches WHERE status = 'processing'"
        ).fetchall()
        for batch in batches:
            connection.execute(
                "UPDATE analysis_results SET status = 'error', error_message = '服务重启导致分析中断，请重新发起分析。' "
                "WHERE batch_id = ? AND status IN ('pending', 'processing')",
                (batch["id"],),
            )
            row = connection.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(status = 'success'), 0) AS s, COALESCE(SUM(status = 'error'), 0) AS e "
                "FROM analysis_results WHERE batch_id = ?",
                (batch["id"],),
            ).fetchone()
            connection.execute(
                "UPDATE analysis_batches SET status = 'done', success_count = ?, error_count = ? WHERE id = ?",
                (row["s"], row["e"], batch["id"]),
            )

def retry_failed(batch_id: int) -> dict:
    """重新分析该批次中 status='error' 的失败记录，成功记录不重复调用模型。

    重试时复用该批次原始 Prompt（prompt_id），保证同一批数据口径一致；
    只更新失败行，success/error 计数在批次现有值上增量修正。
    """
    with _batch_lock:
        batch = get_batch(batch_id)
        rule = rules.get_rule(batch["quality_rule_id"])
        prompt = prompt_service.get_prompt(batch["prompt_id"])
        if prompt is None:
            raise AnalysisError("该批次关联的 Prompt 已不存在，无法重试。")
        if not llm_service.configured():
            raise ApiNotConfigured("未配置 LLM API：请先配置 LLM_API_BASE / LLM_API_KEY / LLM_MODEL 后重启服务。")
        rule_text = quality_rule_text(rule)
        with connect() as connection:
            failed = [dict(row) for row in connection.execute(
                """SELECT r.id, r.row_number, r.conversation, c.intent_level AS original_intent_level,
                          c.status AS call_status
                   FROM analysis_results r
                   LEFT JOIN conversations c ON c.upload_id = ? AND c.row_number = r.row_number
                   WHERE r.batch_id = ? AND r.status = 'error' ORDER BY r.row_number""",
                (batch["upload_id"], batch_id),
            )]
        if not failed:
            return get_batch(batch_id)
        success = batch["success_count"]
        error = batch["error_count"]
        for result in failed:
            try:
                special = special_case_result(result.get("call_status") or "", result["conversation"], result.get("original_intent_level") or "")
                if special is not None:
                    _update_result(result["id"], {**special, "status": "success", "error_message": ""})
                    success += 1
                    error -= 1
                    continue
                _update_result(result["id"], {"status": "processing", "error_message": ""})
                call_status = result.get("call_status") or ""
                system_prompt = render_prompt(prompt["system_prompt"], batch["brand"], rule_text, result["conversation"], result["original_intent_level"], call_status)
                user_prompt = render_prompt(prompt["user_prompt"], batch["brand"], rule_text, result["conversation"], result["original_intent_level"], call_status)
                output = llm_service.analyze_conversation(system_prompt, user_prompt)
                output = fix_misjudged_not_connected(call_status, result.get("original_intent_level") or "", output)
                output = fix_inconsistent_high_intent(output)
                output = fix_inconsistent_intent(output)
                output = fix_underjudged_intent(output)
                output = fix_underjudged_high_intent(output)
                output = fix_validity_by_intent(output)
                _update_result(result["id"], {**output, "status": "success", "error_message": ""})
                success += 1
                error -= 1
            except Exception as error_item:
                logger.warning("Retry row %s of batch %s failed: %s", result["id"], batch_id, error_item)
                _update_result(result["id"], {"status": "error", "error_message": str(error_item)[:2000]})
        _update_batch_counts(batch_id, success, error)
        return get_batch(batch_id)
