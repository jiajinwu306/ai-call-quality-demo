# -*- coding: utf-8 -*-
"""MCP Server 单元测试。

Run with: .venv/Scripts/python.exe -m unittest discover -s backend/tests -v

- LLM 全程 mock，不依赖真实 API key；
- 独立临时数据库，不碰真实 quality.db；
- 覆盖：工具注册完整 / upload 非法路径中文报错 / start→progress→results 全链路 /
  读写工具不触发 LLM / badcase 标记 upsert。
"""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

# 必须在导入 app 前设置（app.core.config 读取环境变量）
os.environ["LLM_API_BASE"] = "https://example.invalid/v1"
os.environ["LLM_API_KEY"] = "test-key"
os.environ["LLM_MODEL"] = "test-model"
os.environ["QUALITY_SQLITE_WAL"] = "0"

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # mcp_server.py 在项目根
sys.path.insert(0, str(ROOT / "backend"))

import app.core.database as database_module
from app.core.database import connect
from app.schemas.prompts import PromptInput
from app.schemas.rules import RuleInput
from app.services import llm_service
from app.services import rules as rules_service
from app.services import prompt_service

import mcp_server


def _fake_intent_result(system_prompt: str, user_prompt: str) -> dict:
    return {
        "validity": "有效",
        "validity_reason": "客户表达购车意向",
        "intent_level": "有意向",
        "intent_reason": "客户明确购车意向并询问车型与价格",
    }


def _fake_asr_result(system_prompt: str, user_prompt: str) -> dict:
    # 与 llm_service._normalize_asr_result 输出一致的字段（asr_ 前缀）
    return {
        "asr_risk_result": "正常",
        "asr_is_badcase": 0,
        "asr_risk_type": "NONE",
        "asr_risk_entity": "",
        "asr_customer_expression": "",
        "asr_robot_understanding": "",
        "asr_correction_occurred": 0,
        "asr_correction_description": "",
        "asr_impact_occurred": 0,
        "asr_impact_description": "",
        "asr_need_audio_check": 0,
        "asr_reason": "未发现关键信息不一致",
    }


class McpServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cache = ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(dir=cache)
        cls.database = Path(cls.temporary.name) / "mcp.db"
        cls.original_database = database_module.DATABASE_PATH
        database_module.DATABASE_PATH = cls.database
        # 建库建表
        from app.core.database import initialize_database
        initialize_database(cls.database)
        cls.addClassCleanup(cls.cleanup)

    @classmethod
    def cleanup(cls):
        database_module.DATABASE_PATH = cls.original_database
        cls.temporary.cleanup()

    def setUp(self):
        with connect(self.database) as connection:
            for table in ("asr_results", "asr_batches", "badcases", "analysis_results",
                          "analysis_batches", "prompts", "conversations",
                          "conversation_uploads", "quality_rules"):
                connection.execute(f"DELETE FROM {table}")
        # 准备品牌、Prompt
        rules_service.save_rule(RuleInput(
            name="品牌 A", description="测试",
            validity_rules="有效：客户表达购车意向\n无效：客户明确拒绝", intent_rules="高意向：明确到店时间\n有意向：购车意向+车型+所在地\n无意向：拒绝",
        ))
        prompt_service.create_prompt(PromptInput(
            brand="品牌 A", name="品牌 A 质检 Prompt", version="V1.0",
            system_prompt="你是一名{{brand}}汽车销售AI质检专家。",
            user_prompt="请分析：\n{{quality_rule}}\n\n通话：\n{{conversation}}\n\n输出JSON。",
        ))

    def _upload_ready(self):
        """造一个上传好记录的数据集，返回 upload_id。"""
        buffer = io.BytesIO()
        pd.DataFrame({
            "线索ID": ["L001", "L002"],
            "客户手机号": ["13800000001", "13800000002"],
            "意向等级": ["有意向", "无意向"],
            "状态": ["已接通", "已接通"],
            "对话内容": ["客户：我想看看车型 A多少钱。机器人：您在城市 E吗？客户：对。",
                     "客户：不需要了。机器人：好的打扰了。"],
        }).to_excel(buffer, index=False, engine="openpyxl")
        buffer.seek(0)
        records = mcp_server.uploads.parse_conversation_file(buffer.getvalue(), "test.xlsx")
        return mcp_server.uploads.store_upload("test.xlsx", records)["id"]

    # ---------- 工具注册完整 ----------
    def test_tools_registered(self):
        tools = mcp_server.mcp._tool_manager._tools
        expected = {
            "qc_health", "qc_list_brands", "qc_upload", "qc_start_analysis",
            "qc_get_progress", "qc_get_review_results", "qc_export_results",
            "qc_mark_badcase", "qc_badcase_stats", "qc_get_asr_results",
        }
        self.assertEqual(expected, set(tools.keys()))

    # ---------- upload 非法路径中文报错 ----------
    def test_upload_missing_file_returns_chinese_error(self):
        result = mcp_server.qc_upload(str(self.database.parent / "不存在.xlsx"))
        self.assertIn("error", result)
        self.assertIn("文件不存在", result["error"])

    def test_upload_wrong_extension_returns_chinese_error(self):
        tmp = Path(self.temporary.name) / "note.txt"
        tmp.write_text("hello", encoding="utf-8")
        result = mcp_server.qc_upload(str(tmp))
        self.assertIn("error", result)
        self.assertIn("仅支持 .xlsx", result["error"])

    def test_upload_ok(self):
        upload_id = self._upload_ready()
        self.assertIsInstance(upload_id, int)
        self.assertGreater(upload_id, 0)

    def _run_batch_to_done(self, upload_id: int, brand: str = "品牌 A") -> int:
        """在 mock 上下文内启动质检并轮询到意向 + ASR 都完成，返回 batch_id。

        关键：后台线程在 start_analysis 返回后才真正执行，若 mock 上下文
        在 start 时退出，线程里的 LLM 调用就是真实的——所以轮询必须放在
        mock 上下文内。
        """
        with mock.patch.object(llm_service, "analyze_conversation",
                               side_effect=_fake_intent_result), \
             mock.patch.object(llm_service, "analyze_asr", side_effect=_fake_asr_result):
            started = mcp_server.qc_start_analysis(upload_id, brand)
            self.assertNotIn("error", started)
            batch_id = started["batch_id"]
            progress = None
            for _ in range(200):
                progress = mcp_server.qc_get_progress(batch_id)
                if progress.get("status") == "done" and progress["asr"].get("status") == "done":
                    break
                time.sleep(0.1)
            self.assertEqual(progress.get("status"), "done")
            self.assertEqual(progress["asr"].get("status"), "done")
            return batch_id

    # ---------- start → progress → results 全链路（mock LLM） ----------
    def test_full_flow_start_progress_results(self):
        upload_id = self._upload_ready()
        with mock.patch.object(llm_service, "analyze_conversation",
                               side_effect=_fake_intent_result), \
             mock.patch.object(llm_service, "analyze_asr", side_effect=_fake_asr_result):
            started = mcp_server.qc_start_analysis(upload_id, "品牌 A")
            self.assertNotIn("error", started)
            self.assertEqual(started["brand"], "品牌 A")
            self.assertEqual(started["prompt_version"], "V1.0")
            batch_id = started["batch_id"]
            progress = None
            for _ in range(200):
                progress = mcp_server.qc_get_progress(batch_id)
                if progress.get("status") == "done" and progress["asr"].get("status") == "done":
                    break
                time.sleep(0.1)
        self.assertEqual(progress.get("status"), "done")
        self.assertEqual(progress.get("total"), 2)
        self.assertEqual(progress.get("success_count"), 2)

        results = mcp_server.qc_get_review_results(batch_id, limit=50, only_mismatch=True)
        self.assertNotIn("error", results)
        # 第一条原判"有意向"与 AI 一致 → 不进入 mismatch；第二条原判"无意向"（品牌 A）→ 不理会
        # 因此 mismatch 列表应为空
        self.assertEqual(results["rows"], [])

    # ---------- 读写分离：纯读工具绝不触发 LLM ----------
    def test_read_tools_never_call_llm(self):
        upload_id = self._upload_ready()
        batch_id = self._run_batch_to_done(upload_id)

        with mock.patch.object(llm_service, "analyze_conversation") as conv_mock, \
             mock.patch.object(llm_service, "analyze_asr") as asr_mock:
            mcp_server.qc_get_review_results(batch_id, only_mismatch=True)
            mcp_server.qc_badcase_stats(batch_id)
            mcp_server.qc_get_asr_results(batch_id)
            mcp_server.qc_list_brands()
            mcp_server.qc_health()
            conv_mock.assert_not_called()
            asr_mock.assert_not_called()

    # ---------- badcase 标记 upsert ----------
    def test_badcase_mark_upsert(self):
        upload_id = self._upload_ready()
        batch_id = self._run_batch_to_done(upload_id)

        first = mcp_server.qc_mark_badcase(batch_id, 1, "意向判断错误",
                                           correct_intent_level="高意向", reason="漏判到店时间")
        self.assertEqual(first["ok"], True)
        # 重复标记 = 更新，不产生新行
        second = mcp_server.qc_mark_badcase(batch_id, 1, "其他", reason="改判")
        self.assertEqual(second["ok"], True)
        stats = mcp_server.qc_badcase_stats(batch_id)
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["by_type"]["其他"], 1)
        self.assertEqual(stats["by_type"]["意向判断错误"], 0)
        # 非法错误类型 → 中文报错
        bad = mcp_server.qc_mark_badcase(batch_id, 2, "乱写的类型")
        self.assertIn("error", bad)
        self.assertIn("无效的错误类型", bad["error"])

    # ---------- 不存在批次的中文错误 ----------
    def test_unknown_batch_chinese_error(self):
        result = mcp_server.qc_get_progress(999999)
        self.assertIn("error", result)
        self.assertIn("分析任务不存在", result["error"])

    # ---------- 导出 ----------
    def test_export_results(self):
        upload_id = self._upload_ready()
        batch_id = self._run_batch_to_done(upload_id)
        exported = mcp_server.qc_export_results(batch_id)
        self.assertNotIn("error", exported)
        path = Path(exported["saved_path"])
        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".xlsx")


if __name__ == "__main__":
    unittest.main()
