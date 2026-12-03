# -*- coding: utf-8 -*-
"""MCP Server —— 让本地 AI 客户端（Codex / Cursor / ZCode / Claude 桌面版）
像调用内置工具一样调用本工具的质检能力。

- 传输：stdio（本机，无远程/网络）
- 架构：进程内直接 import app.services 复用现有逻辑（数据库、幂等迁移、兜底修正、
  自动触发 ASR 全部复用），不通过 HTTP 调 FastAPI，可独立于网页服务运行。
- 环境变量与网页端一致：LLM_API_BASE / LLM_API_KEY / LLM_MODEL / QUALITY_DATABASE_PATH。
- 运行：python mcp_server.py

设计红线：
1. 长任务两段式：qc_start_analysis 只负责启动立即返回，进度靠 qc_get_progress 轮询；
   任何工具都不阻塞等待分析完成。
2. 读写分离：qc_get_review_results / qc_badcase_stats / qc_get_asr_results / qc_list_brands
   是纯读工具，内部不得有任何触发 LLM 调用的路径。
3. 错误中文透传：AnalysisError / AsrError / 上传校验错误原样返回给 AI，不裸 traceback。
"""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from app.services import (  # noqa: E402
    analysis_service,
    asr_service,
    badcase_service,
    export_service,
    llm_service,
    uploads,
)
from app.services.analysis_service import AnalysisError  # noqa: E402

APP_VERSION = "1.0.0-demo"

mcp = FastMCP("AI质检工具")


def _err(exc: Exception) -> dict:
    """把业务异常转成中文返回体，AI 可直接口播。"""
    return {"error": str(exc)}


@mcp.tool()
def qc_health() -> dict:
    """探测质检工具服务是否可用：返回服务/数据库/LLM 配置状态与版本。"""
    result = {
        "service_ok": True,
        "db_ok": False,
        "llm_configured": llm_service.configured(),
        "llm_model": llm_service.model_name(),
        "version": APP_VERSION,
    }
    try:
        from app.core.database import connect
        with connect() as connection:
            connection.execute("SELECT 1 FROM quality_rules LIMIT 1")
        result["db_ok"] = True
    except Exception as exc:  # noqa: BLE001
        result["db_ok"] = False
        result["error"] = str(exc)
    return result


@mcp.tool()
def qc_list_brands() -> dict:
    """列出全部可质检品牌及其 Prompt 版本、是否就绪、导出字段配置。只读，不触发 LLM。"""
    try:
        options = analysis_service.get_options()
        return {"brands": options.get("brands", [])}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_upload(file_path: str) -> dict:
    """上传一个 Excel 话单文件（.xlsx，绝对路径）到质检工具，返回 upload_id。

    相对路径会自动解析；Windows 反斜杠/正斜杠都接受。文件必须存在且为 .xlsx。
    """
    try:
        path = Path(file_path).expanduser().resolve()
        if not path.exists():
            raise AnalysisError(f"文件不存在：{path}")
        if path.suffix.lower() != ".xlsx":
            raise AnalysisError(f"仅支持 .xlsx 文件，收到：{path.suffix or '无扩展名'}")
        if not path.is_file():
            raise AnalysisError(f"不是有效文件：{path}")
        content = path.read_bytes()
        records = uploads.parse_conversation_file(content, path.name)
        upload = uploads.store_upload(path.name, records)
        return {
            "upload_id": upload["id"],
            "file_name": upload["file_name"],
            "row_count": upload["row_count"],
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_start_analysis(upload_id: int, brand: str) -> dict:
    """启动意向质检（后台异步执行，立即返回）。意向分析完成后 ASR 一致性检测会自动跟跑，
    用 qc_get_progress 轮询进度（含 ASR）。"""
    try:
        batch = analysis_service.start_analysis(upload_id, brand)
        return {
            "batch_id": batch["id"],
            "brand": batch["brand"],
            "prompt_version": batch["prompt_version"],
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_get_progress(batch_id: int) -> dict:
    """查询质检批次进度：意向（status/total/success/error）+ ASR（status + 汇总）。轮询用。"""
    try:
        batch = analysis_service.get_batch(batch_id)
        asr_batch = asr_service.get_asr_batch(batch_id)
        asr_summary = asr_service.summarize_asr(batch_id)
        return {
            "status": batch["status"],
            "total": batch["total_count"],
            "success_count": batch["success_count"],
            "error_count": batch["error_count"],
            "brand": batch["brand"],
            "prompt_version": batch["prompt_version"],
            "asr": {
                "status": (asr_batch or {}).get("status", "not_started"),
                "total": asr_summary.get("total", 0),
                "success": asr_summary.get("success", 0),
                "error": asr_summary.get("error", 0),
                "summary": {k: v for k, v in asr_summary.items()
                            if k not in ("total", "success", "error", "status")},
            },
        }
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_get_review_results(batch_id: int, limit: int = 50, only_mismatch: bool = True) -> dict:
    """获取该批次的复核结果（AI 意向等级与原判不一致的行；原判为空/品牌 A无意向不参与）。
    纯只读，绝不触发 LLM。conversation 截断到 300 字避免撑爆 AI 上下文。
    """
    try:
        rows = analysis_service.get_results(batch_id, only_mismatch=only_mismatch)
        if limit > 0:
            rows = rows[:limit]
        out = []
        for row in rows:
            out.append({
                "row_number": row.get("row_number"),
                "lead_id": row.get("lead_id") or "",
                "phone": row.get("phone") or "",
                "original_intent_level": row.get("original_intent_level") or "",
                "intent_level": row.get("intent_level") or "",
                "intent_reason": row.get("intent_reason") or "",
                "status": row.get("status") or "",
                "conversation": (row.get("conversation") or "")[:300],
            })
        return {"rows": out, "total": len(rows)}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_export_results(batch_id: int) -> dict:
    """把该批次复核结果导出为 Excel，保存到项目 exports 目录，返回文件绝对路径。
    直接读库生成，不再次调用大模型。"""
    try:
        buffer, file_name = export_service.build_export_xlsx(batch_id)
        export_dir = PROJECT_ROOT / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        saved_path = export_dir / file_name
        saved_path.write_bytes(buffer.getvalue())
        return {"saved_path": str(saved_path)}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_mark_badcase(batch_id: int, row_number: int, error_type: str,
                    correct_intent_level: str = "", reason: str = "") -> dict:
    """把某行标记为 Badcase（AI 判错的人工反馈）。error_type 可选：
    意向判断错误 / 有效性判断错误 / 流程错误 / 知识错误 / 其他。
    同一行重复标记 = 更新。"""
    try:
        saved = badcase_service.mark_badcase(
            batch_id, row_number, error_type,
            correct_intent_level=correct_intent_level, reason=reason,
        )
        return {"ok": True, "error_type": saved["error_type"], "row_number": saved["row_number"]}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_badcase_stats(batch_id: int) -> dict:
    """按错误类型统计本批次已标记的 Badcase。只读。"""
    try:
        return badcase_service.badcase_stats(batch_id)
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool()
def qc_get_asr_results(batch_id: int, badcase_only: bool = False,
                       risk_result: str = "", limit: int = 50) -> dict:
    """获取 ASR/对话一致性检测结果（独立于意向模块）。纯只读，不触发 LLM。
    badcase_only=True 只看 badcase（已影响）；risk_result 可精确匹配
    （正常/疑似异常-未影响/疑似异常-已纠正/疑似异常-已影响/无法判断-客户仅单字回应）。
    常用场景：AI 问「哪些是已影响级别的 badcase」。"""
    try:
        rows = asr_service.get_asr_results(
            batch_id, badcase_only=badcase_only, risk_result=risk_result,
        )
        if limit > 0:
            rows = rows[:limit]
        out = []
        for row in rows:
            out.append({
                "row_number": row.get("row_number"),
                "lead_id": row.get("lead_id") or "",
                "phone": row.get("phone") or "",
                "asr_risk_result": row.get("asr_risk_result") or "",
                "asr_is_badcase": bool(row.get("asr_is_badcase")),
                "asr_risk_type": row.get("asr_risk_type") or "",
                "asr_risk_entity": row.get("asr_risk_entity") or "",
                "asr_customer_expression": row.get("asr_customer_expression") or "",
                "asr_robot_understanding": row.get("asr_robot_understanding") or "",
                "asr_reason": row.get("asr_reason") or "",
            })
        return {"rows": out, "total": len(out)}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


if __name__ == "__main__":
    # stdio 传输，独立于网页服务运行
    mcp.run()
