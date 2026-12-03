"""LLM call module.

All calls go through OpenAI-compatible chat completions so GPT, Claude (via an
OpenAI-compatible gateway) and other compatible models can be swapped by only
changing environment variables. Credentials live in environment variables:
- LLM_API_BASE: base URL, e.g. https://api.deepseek.com or https://api.openai.com/v1
- LLM_API_KEY:  API key
- LLM_MODEL:    model name, e.g. deepseek-chat / gpt-4o-mini
"""
import json
import logging
import re
import time

import httpx

from app.core.config import LLM_API_BASE, LLM_API_KEY, LLM_MODEL

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT = 240.0
MAX_RETRIES = 2
RETRY_BACKOFF = 3.0

class LLMError(Exception):
    pass

def configured() -> bool:
    return bool(LLM_API_BASE and LLM_API_KEY and LLM_MODEL)

def model_name() -> str:
    return LLM_MODEL

def _normalize_base(base: str) -> str:
    base = (base or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise LLMError("LLM_API_BASE 必须是 http:// 或 https:// 开头的地址。")
    if not base.endswith("/chat/completions"):
        base += "/chat/completions"
    return base

def parse_json_response(text: str) -> dict:
    """Extract a JSON object from a model response, tolerating fences and prose.

    Also unwraps an OpenAI-style chat.completion envelope
    ({"choices":[{"message":{"content":"<json>"}}]}) so compatible gateways work.
    """
    def unwrap(data):
        if not isinstance(data, dict):
            return data
        choices = data.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                content = message["content"].strip()
                if content:
                    try:
                        inner = json.loads(content)
                        if isinstance(inner, dict):
                            return inner
                    except Exception:
                        pass
                    start = content.find("{")
                    end = content.rfind("}")
                    if start != -1 and end > start:
                        try:
                            inner = json.loads(content[start:end + 1])
                            if isinstance(inner, dict):
                                return inner
                        except Exception:
                            pass
        return data

    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return unwrap(data)
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            data = json.loads(cleaned[start:end + 1])
            if isinstance(data, dict):
                return unwrap(data)
        except Exception:
            pass
    raise LLMError("大模型返回的 JSON 格式无法解析，请检查 Prompt 输出要求或更换模型。")

def normalize_result(data: dict) -> dict:
    """Keep only the fields the analysis engine stores, with sane length caps."""
    def clean(value, limit):
        text = str(value or "").strip()
        return text[:limit]
    return {
        "validity": clean(data.get("validity"), 100),
        "validity_reason": clean(data.get("validity_reason"), 5000),
        "intent_level": clean(data.get("intent_level"), 100),
        "intent_reason": clean(data.get("intent_reason"), 5000),
    }

def _retryable(message: str) -> bool:
    """Transient errors (timeout / connection / server 5xx) deserve a retry;
    config errors and unparsable JSON do not."""
    return ("超时" in message) or ("无法连接" in message) or ("接口返回错误" in message)

def _analyze_once(system_prompt: str, user_prompt: str) -> dict:
    if not configured():
        raise LLMError("未配置 LLM API：请在环境变量中设置 LLM_API_BASE、LLM_API_KEY、LLM_MODEL 后重启服务。")
    url = _normalize_base(LLM_API_BASE)
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
    }
    headers = {"Authorization": f"Bearer {LLM_API_KEY}"}
    json_text = None
    for use_json_mode in (True, False):
        body = dict(payload)
        if use_json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            response = httpx.post(url, json=body, headers=headers, timeout=REQUEST_TIMEOUT)
        except httpx.TimeoutException:
            raise LLMError("调用大模型超时，请稍后重试或检查 LLM_API_BASE。")
        except httpx.RequestError as error:
            raise LLMError(f"无法连接大模型服务：{error.__class__.__name__}")
        if response.status_code in (400, 422) and use_json_mode:
            # Some compatible endpoints do not support response_format.
            continue
        if response.status_code >= 300:
            raise LLMError(f"大模型接口返回错误（HTTP {response.status_code}），请检查 LLM_API_KEY、LLM_MODEL 与接口地址。")
        json_text = response.text
        break
    if not json_text:
        raise LLMError("大模型接口返回异常，请稍后重试。")
    logger.info("LLM call finished, %s chars returned", len(json_text))
    return normalize_result(parse_json_response(json_text))

def analyze_conversation(system_prompt: str, user_prompt: str) -> dict:
    """Send one conversation to the model and return the parsed result dict.

    Transient failures (timeout / connection / HTTP 5xx) are retried with a
    short backoff; config errors and unparsable JSON fail immediately.
    Raises LLMError with a Chinese message on any final failure.
    """
    last_error = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            return _analyze_once(system_prompt, user_prompt)
        except LLMError as error:
            if attempt >= MAX_RETRIES or not _retryable(str(error)):
                raise
            last_error = error
            time.sleep(RETRY_BACKOFF * (attempt + 1))
    raise last_error


# ---------------------------------------------------------------------------
# ASR / 对话一致性风险检测 —— 独立调用，不复用意向结果字段。
# ---------------------------------------------------------------------------
_ASR_RESULT_FIELDS = (
    "asr_risk_result", "asr_is_badcase", "asr_risk_type", "asr_risk_entity",
    "asr_customer_expression", "asr_robot_understanding",
    "asr_correction_occurred", "asr_correction_description",
    "asr_impact_occurred", "asr_impact_description",
    "asr_need_audio_check", "asr_reason",
)


def _normalize_asr_result(data: dict) -> dict:
    """Keep only the ASR module's own fields, with length caps."""
    def text(value, limit):
        return str(value if value is not None else "").strip()[:limit]

    def flag(value):
        if isinstance(value, bool):
            return 1 if value else 0
        return 1 if str(value).strip().lower() in ("true", "1", "yes", "是") else 0

    return {
        "asr_risk_result": text(data.get("risk_result"), 100),
        "asr_is_badcase": flag(data.get("is_badcase")),
        "asr_risk_type": text(data.get("risk_type"), 50),
        "asr_risk_entity": text(data.get("risk_entity"), 200),
        "asr_customer_expression": text(data.get("customer_expression"), 2000),
        "asr_robot_understanding": text(data.get("robot_understanding"), 2000),
        "asr_correction_occurred": flag(data.get("correction_occurred")),
        "asr_correction_description": text(data.get("correction_description"), 2000),
        "asr_impact_occurred": flag(data.get("impact_occurred")),
        "asr_impact_description": text(data.get("impact_description"), 2000),
        "asr_need_audio_check": flag(data.get("need_audio_check")),
        "asr_reason": text(data.get("reason"), 5000),
    }


def analyze_asr(system_prompt: str, user_prompt: str) -> dict:
    """ASR/对话一致性分析：与意向分析完全独立的 Prompt 与字段。"""
    last_error = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            if not configured():
                raise LLMError("未配置 LLM API。")
            url = _normalize_base(LLM_API_BASE)
            payload = {
                "model": LLM_MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.1,
            }
            headers = {"Authorization": f"Bearer {LLM_API_KEY}"}
            raw_text = None
            for use_json_mode in (True, False):
                body = dict(payload)
                if use_json_mode:
                    body["response_format"] = {"type": "json_object"}
                try:
                    response = httpx.post(url, json=body, headers=headers, timeout=REQUEST_TIMEOUT)
                except httpx.TimeoutException:
                    raise LLMError("调用大模型超时。")
                except httpx.RequestError as error:
                    raise LLMError(f"无法连接大模型服务：{error.__class__.__name__}")
                if response.status_code in (400, 422) and use_json_mode:
                    continue
                if response.status_code >= 300:
                    raise LLMError(f"大模型接口返回错误（HTTP {response.status_code}）。")
                raw_text = response.text
                break
            if not raw_text:
                raise LLMError("大模型接口返回异常。")
            return _normalize_asr_result(parse_json_response(raw_text))
        except LLMError as error:
            if attempt >= MAX_RETRIES or not _retryable(str(error)):
                raise
            last_error = error
            time.sleep(RETRY_BACKOFF * (attempt + 1))
    raise last_error
