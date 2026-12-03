"""Run with: .venv/Scripts/python.exe -m unittest discover -s backend/tests -v

The LLM is mocked so these tests run without a real API key. Environment
variables are set before importing the app so the engine is "configured".
"""
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import pandas as pd
from openpyxl import load_workbook

# Must be set before app.core.config is imported by any app module.
os.environ["LLM_API_BASE"] = "https://example.invalid/v1"
os.environ["LLM_API_KEY"] = "test-key"
os.environ["LLM_MODEL"] = "test-model"
os.environ["QUALITY_SQLITE_WAL"] = "0"

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.core.database import connect
from app.services import llm_service

class AnalysisIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uvicorn
        import app.core.database as database_module
        cache = ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(dir=cache)
        cls.database = Path(cls.temporary.name) / "api.db"
        cls.original_database = database_module.DATABASE_PATH
        database_module.DATABASE_PATH = cls.database
        cls.asr_patcher = mock.patch("app.services.asr_service.start_asr_for_batch", return_value=None)
        cls.asr_patcher.start()
        cls.addClassCleanup(cls.asr_patcher.stop)
        from app.main import app
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.base = f"http://127.0.0.1:{port}"
        cls.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.cleanup)
        for _ in range(150):
            if cls.server.started:
                return
            time.sleep(0.1)
        raise RuntimeError("Test server failed to start")

    @classmethod
    def cleanup(cls):
        import app.core.database as database_module
        cls.server.should_exit = True
        cls.thread.join(timeout=10)
        if cls.thread.is_alive():
            raise RuntimeError("Test server failed to stop")
        database_module.DATABASE_PATH = cls.original_database
        cls.temporary.cleanup()

    def setUp(self):
        self.rule_payload = dict(name="品牌 B", description="测试",
                                 validity_rules="有效：客户表达购车意向\n无效：客户拒绝",
                                 intent_rules="高意向：主动询价\n低意向：简单了解\n无意向：明确拒绝")
        self.prompt_payload = dict(brand="品牌 B", name="品牌 B 质检 Prompt", version="V1.0",
                                   system_prompt="你是一名{{brand}}汽车销售AI质检专家。",
                                   user_prompt="请分析：\n{{quality_rule}}\n\n通话：\n{{conversation}}\n\n输出JSON。")
        with connect(self.database) as connection:
            for table in ("analysis_results", "analysis_batches", "prompts",
                          "conversations", "conversation_uploads", "quality_rules"):
                connection.execute(f"DELETE FROM {table}")

    def api(self, method="GET", path="/api/quality-rules", payload=None):
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type":"application/json"} if payload is not None else {},
            method=method,
        )
        try:
            response = urllib.request.urlopen(request, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            return response.status, json.loads(body) if body else None

    def upload_xlsx(self, values):
        buffer = io.BytesIO()
        pd.DataFrame({0: values}).to_excel(buffer, index=False, header=False, engine="openpyxl")
        return self.post_upload(buffer.getvalue())

    def upload_export_xlsx(self, rows):
        headers = ["通话ID","机器人","客户姓名","呼叫号码","联系电话","意向车型","振铃时长","通话时长",
                   "主叫号码","供应商","开始时间","结束时间","通话状态","对话内容","振铃录音链接",
                   "通话录音链接","振铃提示音asr","小结","意向等级","任务名称","线索ID"]
        buffer = io.BytesIO()
        pd.DataFrame(rows, columns=headers).to_excel(buffer, index=False, engine="openpyxl")
        return self.post_upload(buffer.getvalue())

    def post_upload(self, content):
        boundary = "----testboundary9f8a"
        head = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"通话.xlsx\"\r\n"
            f"Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
        ).encode()
        tail = f"\r\n--{boundary}--\r\n".encode()
        request = urllib.request.Request(
            self.base + "/api/uploads", data=head + content + tail, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())

    def prepare(self, prompt=True, enable_prompt=True):
        status, rule = self.api("POST", "/api/quality-rules", self.rule_payload)
        self.assertEqual(status, 201)
        upload = self.upload_xlsx(["机器人：你好\n客户：我想买车型 A", "机器人：你好\n客户：不需要，谢谢"])
        prompt_id = None
        if prompt:
            status, item = self.api("POST", "/api/prompts", self.prompt_payload)
            self.assertEqual(status, 201)
            prompt_id = item["id"]
            if not enable_prompt:
                self.api("PUT", f"/api/prompts/{prompt_id}/status", {"status": "disabled"})
        return rule, upload, prompt_id

    def wait_batch(self, batch_id, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, batch = self.api(path=f"/api/analyses/{batch_id}")
            self.assertEqual(status, 200)
            if batch["status"] == "done":
                return batch
            time.sleep(0.2)
        raise AssertionError("batch did not finish")

    def test_full_flow_with_mocked_llm(self):
        rule, upload, _ = self.prepare()
        fixed = {"validity":"有效", "validity_reason":"客户表达购车意向", "intent_level":"高意向", "intent_reason":"主动询价"}
        with mock.patch.object(llm_service, "analyze_conversation", return_value=fixed):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 B"})
            self.assertEqual(status, 201)
            self.assertEqual(batch["brand"], "品牌 B")
            self.assertEqual(batch["prompt_version"], "V1.0")
            self.assertEqual(batch["quality_rule_id"], rule["id"])
            self.assertEqual(batch["total_count"], 2)
            finished = self.wait_batch(batch["id"])
            self.assertEqual((finished["success_count"], finished["error_count"]), (2, 0))
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        self.assertEqual(status, 200)
        self.assertEqual([row["validity"] for row in results], ["有效", "有效"])
        self.assertEqual([row["intent_level"] for row in results], ["高意向", "高意向"])
        self.assertEqual([row["status"] for row in results], ["success", "success"])
        status, batches = self.api(path="/api/analyses")
        self.assertEqual(len(batches), 1)
        status, options = self.api(path="/api/analyses/options")
        self.assertTrue(options["llm_configured"])
        brand = options["brands"][0]
        self.assertEqual((brand["brand"], brand["prompt_ready"]), ("品牌 B", True))
        # Analyze again after a prompt edit: the new batch must record the new version.
        self.api("PUT", f"/api/prompts/{batch['prompt_id']}", {**self.prompt_payload, "version": "V1.1"})
        with mock.patch.object(llm_service, "analyze_conversation", return_value=fixed):
            status, batch2 = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 B"})
            self.assertEqual(status, 201)
            self.assertEqual(batch2["prompt_version"], "V1.1")
            self.wait_batch(batch2["id"])

    def test_row_failure_does_not_abort_batch(self):
        _, upload, _ = self.prepare()
        def flaky(system_prompt, user_prompt):
            if "不需要" in user_prompt:
                raise llm_service.LLMError("模拟调用失败")
            return {"validity":"有效", "validity_reason":"原因", "intent_level":"低意向", "intent_reason":"依据"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=flaky):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 B"})
            self.assertEqual(status, 201)
            finished = self.wait_batch(batch["id"])
            self.assertEqual((finished["success_count"], finished["error_count"]), (1, 1))
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        errors = [row for row in results if row["status"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("模拟调用失败", errors[0]["error_message"])

    def test_mismatch_filter_and_lead_phone(self):
        self.api("POST", "/api/quality-rules", self.rule_payload)
        self.api("POST", "/api/prompts", self.prompt_payload)
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 您好\n客户: 我想买车型 A，下周去看", "意向等级": "意向待定",
             "联系电话": "13800000001", "线索ID": "LEAD-001"},
            {"对话内容": "顾问: 您好\n客户: 不需要，谢谢", "意向等级": "无意向",
             "联系电话": "13800000002", "线索ID": "LEAD-002"},
        ])
        def judge(system_prompt, user_prompt):
            return {"validity": "有效", "validity_reason": "r", "intent_level": "高意向" if "想买" in user_prompt else "无意向", "intent_reason": "i"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 B"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, all_rows = self.api(path=f"/api/analyses/{batch['id']}/results")
            status, mismatch = self.api(path=f"/api/analyses/{batch['id']}/results?only_mismatch=true")
        self.assertEqual(len(all_rows), 2)
        self.assertEqual([r["lead_id"] for r in all_rows], ["LEAD-001", "LEAD-002"])
        self.assertEqual([r["phone"] for r in all_rows], ["13800000001", "13800000002"])
        self.assertEqual([r["original_intent_level"] for r in all_rows], ["意向待定", "无意向"])
        # Row 1: 原判断 意向待定 vs AI 高意向 -> mismatch; Row 2: both 无意向 -> filtered out.
        self.assertEqual(len(mismatch), 1)
        self.assertEqual(mismatch[0]["row_number"], 1)
        self.assertEqual(mismatch[0]["intent_level"], "高意向")
        self.assertEqual(mismatch[0]["lead_id"], "LEAD-001")
        self.assertEqual(mismatch[0]["phone"], "13800000001")

    def test_review_scope_brand_a_and_original_level_in_prompt(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 嗯", "意向等级": "", "联系电话": "13800000001", "线索ID": "L1"},
            {"对话内容": "顾问: 您好\n客户: 不想买", "意向等级": "无意向", "联系电话": "13800000002", "线索ID": "L2"},
            {"对话内容": "顾问: 您好\n客户: 想买车型 A", "意向等级": "意向待定", "联系电话": "13800000003", "线索ID": "L3"},
            {"对话内容": "顾问: 您好\n客户: 想买车型 A", "意向等级": "高意向", "联系电话": "13800000004", "线索ID": "L4"},
        ])
        seen = []
        def judge(system_prompt, user_prompt):
            seen.append(user_prompt)
            return {"validity": "有效", "validity_reason": "r", "intent_level": "高意向", "intent_reason": "i"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, mismatch = self.api(path=f"/api/analyses/{batch['id']}/results?only_mismatch=true")
        # 品牌 A：原判为空(L1)与无意向(L2)均排除；L4 高意向 vs AI高意向 一致不保留；仅 L3 保留
        self.assertEqual(len(mismatch), 1)
        self.assertEqual(mismatch[0]["lead_id"], "L3")
        self.assertEqual(mismatch[0]["original_intent_level"], "意向待定")
        # 原判被传入 Prompt；空原判渲染为占位
        self.assertEqual(len(seen), 4)
        self.assertIn("（空）", seen[0])
        self.assertIn("无意向", seen[1])
        self.assertIn("意向待定", seen[2])
        self.assertIn("高意向", seen[3])

    def test_special_call_status_deterministic(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 无法接听，录音完成后挂断", "意向等级": "意向待定", "通话状态": "已接通-语音留言", "线索ID": "S1", "联系电话": "13800000001"},
            {"对话内容": "顾问: 喂您好\n客户: 谢谢，请不要挂断电话", "意向等级": "意向待定", "通话状态": "已接通-语音助手", "线索ID": "S2", "联系电话": "13800000002"},
            {"对话内容": "顾问: 喂您好\n客户: 嗯", "意向等级": "高意向", "通话状态": "已接通-沟通小于等于2轮", "线索ID": "S3", "联系电话": "13800000003"},
            {"对话内容": "顾问: 喂您好\n客户: 嗯", "意向等级": "意向待定", "通话状态": "已接通-沟通小于等于2轮", "线索ID": "S4", "联系电话": "13800000004"},
            {"对话内容": "顾问: 喂您好", "意向等级": "无意向", "通话状态": "已接通-接通后挂断", "线索ID": "S5", "联系电话": "13800000005"},
            {"对话内容": "顾问: 喂您好\n顾问: 可以听到吗", "意向等级": "有意向", "通话状态": "已接通", "线索ID": "S6", "联系电话": "13800000006"},
            {"对话内容": "顾问: 喂您好\n客户: 想买车型 A", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "S7", "联系电话": "13800000007"},
        ])
        calls = []
        def judge(system_prompt, user_prompt):
            calls.append(user_prompt)
            return {"validity": "有效", "validity_reason": "r", "intent_level": "高意向", "intent_reason": "i"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        self.assertEqual((by_lead["S1"]["intent_level"], by_lead["S1"]["validity"]), ("无意向", "无效"))
        self.assertEqual((by_lead["S2"]["intent_level"], by_lead["S2"]["validity"]), ("意向待定", "待定"))
        self.assertEqual((by_lead["S3"]["intent_level"], by_lead["S3"]["validity"]), ("意向待定", "待定"))
        self.assertEqual(by_lead["S4"]["intent_level"], "意向待定")
        self.assertEqual(by_lead["S5"]["intent_level"], "无意向")
        self.assertEqual(by_lead["S6"]["intent_level"], "意向待定")
        self.assertEqual(by_lead["S7"]["intent_level"], "高意向")
        self.assertEqual(len(calls), 1)  # 只有 S7 走 LLM

    def test_llm_misjudged_not_connected_fixed_to_keep_original(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 喂，可以听到吗？我这边信号有点差\n顾问: 听不到您讲话", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "N1", "联系电话": "13800000011"},
            {"对话内容": "顾问: 喂您好\n客户: 您好，请讲\n顾问: 喂您好？可以听到吗", "意向等级": "高意向", "通话状态": "已接通", "线索ID": "N2", "联系电话": "13800000012"},
            {"对话内容": "顾问: 喂您好\n客户: 暂时不考虑，谢谢", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "N3", "联系电话": "13800000013"},
        ])
        def judge(system_prompt, user_prompt):
            if "暂时不考虑，谢谢" in user_prompt:
                return {"validity": "无效", "validity_reason": "客户明确拒绝，不再看车", "intent_level": "无意向", "intent_reason": "客户明确拒绝"}
            return {"validity": "无效", "validity_reason": "通话未接通，无法获取购车意向", "intent_level": "无意向", "intent_reason": "通话未接通，无法获取购车意向"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        # N1/N2：已接通但 LLM 误判“未接通”→ 代码修正为保持原判（积极原判改判待定）
        self.assertEqual((by_lead["N1"]["intent_level"], by_lead["N1"]["validity"]), ("意向待定", "待定"))
        self.assertEqual((by_lead["N2"]["intent_level"], by_lead["N2"]["validity"]), ("意向待定", "待定"))
        self.assertIn("口音", by_lead["N1"]["intent_reason"])
        # N3：非“未接通”理由的无意向判定不被修正
        self.assertEqual((by_lead["N3"]["intent_level"], by_lead["N3"]["validity"]), ("无意向", "无效"))

    def test_high_intent_negated_in_reason_downgraded(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 我看中配版本\n顾问: 您在哪个城市\n客户: 城市 A 区县 A\n顾问: 哪天方便到店？\n客户: 还没确定", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "H1", "联系电话": "13800000021"},
            {"对话内容": "顾问: 喂您好\n客户: 我看中配版本\n顾问: 您在哪个城市\n客户: 城市 A 区县 A\n顾问: 哪天方便到店？\n客户: 周五可以", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "H2", "联系电话": "13800000022"},
        ])
        def judge(system_prompt, user_prompt):
            if "H2" in user_prompt or "周五可以" in user_prompt:
                return {"validity": "有效", "validity_reason": "客户确认周五到店，满足高意向四要素", "intent_level": "高意向", "intent_reason": "客户有购车意向、确认车型 A中配、所在地城市 A 区县 A，并明确确认周五到店"}
            return {"validity": "有效", "validity_reason": "客户未明确确认到店时间，不满足高意向条件", "intent_level": "高意向", "intent_reason": "客户有购车意向、确认中配与城市 A 区县 A，但未明确确认到店时间，最高只能判为有意向"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        # H1：依据否定到店时间 → 高意向被降级为有意向
        self.assertEqual((by_lead["H1"]["intent_level"], by_lead["H1"]["validity"]), ("有意向", "有效"))
        self.assertIn("修正", by_lead["H1"]["intent_reason"])
        # H2：依据确认到店时间 → 高意向保留
        self.assertEqual((by_lead["H2"]["intent_level"], by_lead["H2"]["validity"]), ("高意向", "有效"))

    def test_intent_negated_location_downgraded_to_pending(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 价格超出预算\n顾问: 到店可以谈\n客户: 好的，好的", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "L1", "联系电话": "13800000031"},
            {"对话内容": "顾问: 喂您好\n客户: 价格超出预算\n顾问: 您在哪个城市\n客户: 城市 A\n顾问: 看车型 A中配对吧\n客户: 对", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "L2", "联系电话": "13800000032"},
            {"对话内容": "顾问: 喂您好\n客户: 嗯\n客户: 哦", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "L3", "联系电话": "13800000033"},
        ])
        def judge(system_prompt, user_prompt):
            if "L3" in user_prompt or "哦" in user_prompt:
                return {"validity": "有效", "validity_reason": "客户有应答", "intent_level": "意向待定", "intent_reason": "客户未表达明确意向，判为意向待定"}
            if "L2" in user_prompt or "您在哪个城市" in user_prompt:
                return {"validity": "有效", "validity_reason": "客户有购车意向、明确车型 A车型、确认所在地城市 A，满足有意向要素", "intent_level": "有意向", "intent_reason": "客户有购车意向，明确意向车型车型 A，确认所在地城市 A"}
            return {"validity": "有效", "validity_reason": "客户有购车意向并明确车型车型 A，但未确认所在地和到店时间", "intent_level": "有意向", "intent_reason": "客户有购车意向、明确意向车型（车型 A），但未确认所在地和到店时间，因此最高只能判为有意向"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        # L1：依据否定所在地 → 有意向被降级为意向待定
        self.assertEqual((by_lead["L1"]["intent_level"], by_lead["L1"]["validity"]), ("意向待定", "待定"))
        self.assertIn("修正", by_lead["L1"]["intent_reason"])
        # L2：三要素齐全 → 有意向保留
        self.assertEqual((by_lead["L2"]["intent_level"], by_lead["L2"]["validity"]), ("有意向", "有效"))
        # L3：意向待定但 LLM 给了"有效" → 有效性被强制校正为"待定"
        self.assertEqual((by_lead["L3"]["intent_level"], by_lead["L3"]["validity"]), ("意向待定", "待定"))

    def test_underjudged_intent_upgraded_when_elements_met(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 在看车型 A中配\n顾问: 哪个城市\n客户: 城市 A 区县 A", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "U1", "联系电话": "13800000041"},
            {"对话内容": "顾问: 喂您好\n客户: 价格超出预算\n顾问: 哪个城市\n客户: 城市 A", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "U2", "联系电话": "13800000042"},
            {"对话内容": "顾问: 喂您好\n客户: 嗯", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "U3", "联系电话": "13800000043"},
            {"对话内容": "顾问: 喂您好\n客户: 豪华版多少钱\n顾问: 哪个城市\n客户: 在区县 C啊", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "U4", "联系电话": "13800000044"},
            {"对话内容": "顾问: 喂您好\n客户: 在看车型 A中配\n顾问: 您是在哪个城市呢\n客户: 是的，是的", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "U5", "联系电话": "13800000045"},
            {"对话内容": "顾问: 喂您好\n客户: 还在看车型 A豪华版\n顾问: 在哪个城市用车\n客户: 嗯\n顾问: 具体在哪个区呢\n客户: 是的，是的", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "U6", "联系电话": "13800000046"},
        ])
        def judge(system_prompt, user_prompt):
            if "U2" in user_prompt or "价格超出预算" in user_prompt:
                return {"validity": "待定", "validity_reason": "客户有购车意向（询问价格），但未确认所在地和到店时间", "intent_level": "意向待定", "intent_reason": "客户有购车意向、明确意向车型为车型 A，但未确认所在地和到店时间，不满足有意向条件"}
            if "U3" in user_prompt or "嗯" in user_prompt:
                return {"validity": "待定", "validity_reason": "客户仅零星回应，沟通内容极少，保持原判", "intent_level": "意向待定", "intent_reason": "客户仅零星回应，沟通内容极少，按特殊情形保持原判"}
            if "U4" in user_prompt or "区县 C" in user_prompt:
                return {"validity": "待定", "validity_reason": "客户有购车意向（询问价格、议价），明确意向车型车型 A豪华版，但未确认所在地（客户说'在区县 C'，但区县 C是城市 A的一个区，未明确到城市）", "intent_level": "意向待定", "intent_reason": "客户有购车意向，明确意向车型为车型 A豪华版，但未确认所在地（客户说'在区县 C'，但区县 C是城市 A的一个区，未明确到城市），不满足有意向条件"}
            if "U5" in user_prompt or "是的，是的" in user_prompt:
                return {"validity": "待定", "validity_reason": "客户表示还在看车型 A，并提及关注中配（豪华版），但未明确确认所在地（城市），仅以'是的，是的'回应顾问询问，未提供具体城市信息；同时客户表示'还不确定买不买'，购车意向不明确，判定为意向待定", "intent_level": "意向待定", "intent_reason": "客户表示还在看车型 A，并提及关注中配（豪华版），但未明确确认所在地（城市），仅以'是的，是的'回应顾问询问，未提供具体城市信息；同时客户表示'还不确定买不买'，购车意向不明确。因此不满足'有意向'三要素，判定为意向待定"}
            if "U6" in user_prompt or "还在看车型 A豪华版" in user_prompt:
                return {"validity": "待定", "validity_reason": "客户表示还在看车型 A，有购车意向，且提到中配（豪华版），明确意向车型；但顾问两次询问所在城市，客户均未明确回答城市或区县，仅以'嗯''是的，是的'回应，所在地未确认，不满足'有意向'三要素，故判为意向待定", "intent_level": "意向待定", "intent_reason": "客户表示还在看车型 A，有购车意向，且提到中配（豪华版），明确意向车型；但顾问两次询问所在城市，客户均未明确回答城市或区县，仅以'嗯''是的，是的'回应，所在地未确认，不满足'有意向'三要素，故判为意向待定"}
            return {"validity": "待定", "validity_reason": "客户有购车意向、明确意向车型车型 A中配、确认所在地城市 A 区县 A，但未确认到店时间", "intent_level": "意向待定", "intent_reason": "客户有购车意向，明确意向车型为车型 A中配，确认所在地为城市 A 区县 A，但未明确承诺到店时间，不满足高意向条件；同时客户未明确确认到店，故判为意向待定"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        # U1：依据三要素齐，仅因到店时间判待定 → 提升为有意向
        self.assertEqual((by_lead["U1"]["intent_level"], by_lead["U1"]["validity"]), ("有意向", "有效"))
        self.assertIn("修正", by_lead["U1"]["intent_reason"])
        # U2：依据否定所在地 → 保持意向待定（不提升）
        self.assertEqual(by_lead["U2"]["intent_level"], "意向待定")
        # U3：特殊情形保持原判（依据无三要素肯定）→ 保持意向待定（不提升）
        self.assertEqual(by_lead["U3"]["intent_level"], "意向待定")
        self.assertNotIn("修正", by_lead["U3"]["intent_reason"])
        # U4：AI 引用了客户说的区级地点（'在区县 C'）却判“未确认所在地”→ 视为所在地已确认，提升为有意向
        self.assertEqual((by_lead["U4"]["intent_level"], by_lead["U4"]["validity"]), ("有意向", "有效"))
        self.assertIn("修正", by_lead["U4"]["intent_reason"])
        # U5：依据明确否定所在地（未明确确认所在地，仅'是的，是的'回应）→ 保持意向待定，不得误提升
        self.assertEqual(by_lead["U5"]["intent_level"], "意向待定")
        self.assertNotIn("修正", by_lead["U5"]["intent_reason"])
        # U6：依据写“所在地未确认”“未明确回答城市或区县，仅'嗯''是的，是的'回应”→ 保持意向待定，不得误提升
        self.assertEqual(by_lead["U6"]["intent_level"], "意向待定")
        self.assertNotIn("修正", by_lead["U6"]["intent_reason"])

    def test_underjudged_high_intent_upgraded_when_relative_visit_time(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 在看车型 B豪华版\n顾问: 哪个城市\n客户: 城市 C 区县 D\n顾问: 什么时候方便到店\n客户: 过几天我去看看", "意向等级": "高意向", "通话状态": "已接通", "线索ID": "H3", "联系电话": "13800000051"},
            {"对话内容": "顾问: 喂您好\n客户: 在看车型 B豪华版\n顾问: 哪个城市\n客户: 城市 C 区县 D\n顾问: 什么时候方便到店\n客户: 有空再说吧", "意向等级": "高意向", "通话状态": "已接通", "线索ID": "H4", "联系电话": "13800000052"},
        ])
        def judge(system_prompt, user_prompt):
            if "H3" in user_prompt or "过几天" in user_prompt:
                return {"validity": "有效", "validity_reason": "客户有购车意向、明确车型车型 B豪华版、确认所在地城市 C 区县 D，虽提及过几天去看，但未明确承诺具体到店时间，不满足高意向条件，最高判为有意向", "intent_level": "有意向", "intent_reason": "客户有购车意向、明确意向车型车型 B豪华版、确认所在地城市 C 区县 D，虽提及过几天去看，但未明确承诺具体到店时间，不满足高意向条件，最高判为有意向"}
            return {"validity": "有效", "validity_reason": "客户有购车意向、明确车型车型 B豪华版、确认所在地城市 C 区县 D，但仅表示有空再说，未确认到店时间，最高判为有意向", "intent_level": "有意向", "intent_reason": "客户有购车意向、明确意向车型车型 B豪华版、确认所在地城市 C 区县 D，但仅表示有空再说，未确认到店时间，最高判为有意向"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        # H3：依据提到“过几天去看”→ 提升为高意向
        self.assertEqual((by_lead["H3"]["intent_level"], by_lead["H3"]["validity"]), ("高意向", "有效"))
        self.assertIn("修正", by_lead["H3"]["intent_reason"])
        # H4：仅“有空再说”→ 保持有意向（不提升）
        self.assertEqual(by_lead["H4"]["intent_level"], "有意向")
        self.assertNotIn("修正", by_lead["H4"]["intent_reason"])

    def test_high_intent_downgraded_when_only_dao_shihou(self):
        # 客户仅说“到时候有空过去看”→ 不构成确认到店时间，AI判高意向应降为有意向
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 车型 B豪华版多少钱\n顾问: 哪个城市\n客户: 城市 A 区县 B\n顾问: 什么时候方便到店\n客户: 我到时候有空过去看", "意向等级": "高意向", "通话状态": "已接通", "线索ID": "H5", "联系电话": "13800000053"},
        ])
        def judge(system_prompt, user_prompt):
            return {"validity": "有效", "validity_reason": "客户明确表示还在看车型 B，询问价格，确认所在地为城市 A 区县 B，且主动表示'我到时候有空过去看'，属于客户主动表达的相对时间，视为明确确认到店时间，满足高意向四要素", "intent_level": "高意向", "intent_reason": "客户明确表示还在看车型 B，询问价格，确认所在地为城市 A 区县 B，且主动表示'我到时候有空过去看'，属于客户主动表达的相对时间，视为明确确认到店时间，满足高意向四要素"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        self.assertEqual(by_lead["H5"]["intent_level"], "有意向")
        self.assertIn("修正", by_lead["H5"]["intent_reason"])

    def test_intent_downgraded_when_city_not_confirmed_single_char(self):
        # 客户对“在哪个城市”仅回“哎”→ 所在地未确认，AI判有意向应降为意向待定
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        self.api("POST", "/api/prompts", {
            "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0",
            "system_prompt": "你是质检专家。",
            "user_prompt": "原判：{{original_intent_level}}\n{{conversation}}\n输出JSON。",
        })
        upload = self.upload_export_xlsx([
            {"对话内容": "顾问: 喂您好\n客户: 还在看车型 A\n顾问: 哪个配置\n客户: 豪华版\n顾问: 在哪个城市用车\n客户: 呃。", "意向等级": "意向待定", "通话状态": "已接通", "线索ID": "H6", "联系电话": "13800000054"},
        ])
        def judge(system_prompt, user_prompt):
            return {"validity": "有效", "validity_reason": "客户明确表示还在看车型 A，并确认了意向车型为豪华版，顾问询问所在城市时客户回应'哎'，虽未明确说出城市，但结合上下文，客户已确认所在地（顾问询问'在哪个城市'，客户回应'哎'可视为确认）。客户有购车意向（还在看），明确意向车型（车型 A豪华版），确认所在地，满足'有意向'三要素", "intent_level": "有意向", "intent_reason": "客户明确表示还在看车型 A，并确认了意向车型为豪华版，顾问询问所在城市时客户回应'哎'，虽未明确说出城市，但结合上下文，客户已确认所在地（顾问询问'在哪个城市'，客户回应'哎'可视为确认）。客户有购车意向（还在看），明确意向车型（车型 A豪华版），确认所在地，满足'有意向'三要素"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=judge):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
            self.assertEqual(status, 201)
            self.wait_batch(batch["id"])
            status, results = self.api(path=f"/api/analyses/{batch['id']}/results")
        by_lead = {r["lead_id"]: r for r in results}
        self.assertEqual(by_lead["H6"]["intent_level"], "意向待定")
        self.assertIn("修正", by_lead["H6"]["intent_reason"])

    def test_error_cases(self):
        _, upload, prompt_id = self.prepare()
        # Upload not found
        status, body = self.api("POST", "/api/analyses", {"upload_id": 999, "brand": "品牌 B"})
        self.assertEqual(status, 400)
        self.assertIn("上传", body["detail"])
        # Brand without rule
        status, body = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "不存在的品牌"})
        self.assertEqual(status, 400)
        self.assertIn("质检标准", body["detail"])
        # Rule without prompt: another brand with a rule but no prompt
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A"})
        status, body = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 A"})
        self.assertEqual(status, 400)
        self.assertIn("Prompt", body["detail"])
        # Prompt disabled
        self.api("PUT", f"/api/prompts/{prompt_id}/status", {"status": "disabled"})
        status, body = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 B"})
        self.assertEqual(status, 400)
        self.assertIn("启用", body["detail"])

class ExportIntegrationTest(AnalysisIntegrationTest):
    """品牌差异化导出 + 失败重试。"""

    def download(self, path):
        with urllib.request.urlopen(self.base + path, timeout=30) as response:
            return response.read()

    def start_batch(self, brand, upload_id, fixed):
        with mock.patch.object(llm_service, "analyze_conversation", return_value=fixed):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload_id, "brand": brand})
            self.assertEqual(status, 201)
            return self.wait_batch(batch["id"])

    def test_export_brand_b_only_mismatch_with_validity(self):
        self.api("POST", "/api/quality-rules", self.rule_payload)  # 品牌 B enable_validity=True
        self.api("POST", "/api/prompts", self.prompt_payload)
        upload = self.upload_export_xlsx([
            ["T1", "robot", "张三", "13800000001", "13800000001", "车型 A", 3, 60, "10086", "供应商",
             "2026-09-08 09:00", "2026-09-08 09:01", "已接通", "机器人: 你好\n客户: 想买车型 A",
             "a.wav", "b.wav", "", "", "高意向", "任务A", "L001"],
            ["T2", "robot", "李四", "13800000002", "13800000002", "车型 C", 5, 90, "10086", "供应商",
             "2026-09-08 09:02", "2026-09-08 09:03", "已接通", "机器人: 你好\n客户: 我在对比其他车型",
             "a.wav", "b.wav", "", "", "意向待定", "任务A", "L002"],
            ["T3", "robot", "王五", "13800000003", "13800000003", "车型 A", 4, 70, "10086", "供应商",
             "2026-09-08 09:04", "2026-09-08 09:05", "已接通", "机器人: 你好\n客户: 暂时不考虑",
             "a.wav", "b.wav", "", "", "无意向", "任务A", "L003"],
        ])
        fixed = {"validity": "有效", "validity_reason": "客户表达购车意向", "intent_level": "高意向", "intent_reason": "主动询价"}
        batch = self.start_batch("品牌 B", upload["id"], fixed)
        content = self.download(f"/api/analyses/{batch['id']}/export")
        frame = pd.read_excel(io.BytesIO(content))
        # 核心导出字段（含有效性两列）
        for column in ("线索ID", "客户手机号", "原意向等级", "有效性", "有效性原因", "AI意向等级", "意向判断依据", "状态", "对话内容"):
            self.assertIn(column, frame.columns)
        # 只导出 AI 与原判不一致的行（行2 意向待定->高意向、行3 无意向->高意向；行1 一致不导出）
        self.assertEqual(len(frame), 2)
        self.assertEqual(sorted(frame["线索ID"].tolist()), ["L002", "L003"])
        # 不再追加原始业务列
        for column in ("意向车型", "任务名称", "通话ID"):
            self.assertNotIn(column, frame.columns)
        # 手机号以文本写入
        workbook = load_workbook(io.BytesIO(content))
        sheet = workbook["AI质检结果"]
        headers = [cell.value for cell in sheet[1]]
        phone_column = headers.index("客户手机号") + 1
        self.assertEqual(sheet.cell(row=2, column=phone_column).data_type, "s")
        self.assertEqual(sheet.cell(row=2, column=phone_column).value, "13800000002")

    def test_export_brand_a_only_mismatch_no_validity(self):
        self.api("POST", "/api/quality-rules", {**self.rule_payload, "name": "品牌 A", "enable_validity": False})
        self.api("POST", "/api/prompts", {**self.prompt_payload, "brand": "品牌 A", "name": "品牌 A 质检 Prompt", "version": "V1.0"})
        upload = self.upload_export_xlsx([
            ["T1", "robot", "张三", "13800000001", "13800000001", "车型 A", 3, 60, "10086", "供应商",
             "2026-09-08 09:00", "2026-09-08 09:01", "已接通", "机器人: 你好\n客户: 想买车型 A",
             "a.wav", "b.wav", "", "", "高意向", "任务A", "L001"],
            ["T2", "robot", "李四", "13800000002", "13800000002", "车型 C", 5, 90, "10086", "供应商",
             "2026-09-08 09:02", "2026-09-08 09:03", "已接通", "机器人: 你好\n客户: 不需要，谢谢",
             "a.wav", "b.wav", "", "", "无意向", "任务A", "L002"],
        ])
        fixed = {"validity": "有效", "validity_reason": "客户表达购车意向", "intent_level": "高意向", "intent_reason": "主动询价"}
        batch = self.start_batch("品牌 A", upload["id"], fixed)
        content = self.download(f"/api/analyses/{batch['id']}/export")
        frame = pd.read_excel(io.BytesIO(content))
        # 品牌 A无有效性两列
        self.assertNotIn("有效性", frame.columns)
        self.assertNotIn("有效性原因", frame.columns)
        # 只导出不一致行：行1 高意向->高意向 一致不导出；行2 无意向 品牌 A不参与复核也不导出
        self.assertEqual(len(frame), 0)
        # 用不一致数据验证导出列（6 个核心字段 + 对话内容）；半角/全角冒号都应识别客户已开口
        upload2 = self.upload_export_xlsx([
            ["T1", "robot", "张三", "13800000001", "13800000001", "车型 A", 3, 60, "10086", "供应商",
             "2026-09-08 09:00", "2026-09-08 09:01", "已接通", "机器人: 你好\n客户: 想买车型 A",
             "a.wav", "b.wav", "", "", "意向待定", "任务A", "L001"],
            ["T2", "robot", "李四", "13800000002", "13800000002", "车型 C", 5, 90, "10086", "供应商",
             "2026-09-08 09:02", "2026-09-08 09:03", "已接通", "机器人：你好\n客户：想买车型 A",
             "a.wav", "b.wav", "", "", "意向待定", "任务A", "L002"],
        ])
        batch2 = self.start_batch("品牌 A", upload2["id"], fixed)
        content2 = self.download(f"/api/analyses/{batch2['id']}/export")
        frame2 = pd.read_excel(io.BytesIO(content2))
        self.assertEqual(len(frame2), 2)
        self.assertEqual(list(frame2.columns), ["线索ID", "客户手机号", "原意向等级", "AI意向等级", "意向判断依据", "状态", "对话内容"])
        self.assertEqual(sorted(frame2["线索ID"].tolist()), ["L001", "L002"])

    def test_retry_failed_only_retries_errors(self):
        self.api("POST", "/api/quality-rules", self.rule_payload)
        self.api("POST", "/api/prompts", self.prompt_payload)
        upload = self.upload_xlsx(["机器人：你好\n客户：我想买车型 A", "机器人：你好\n客户：我在对比其他车型"])
        calls = {"n": 0}
        def flaky(system, user):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise llm_service.LLMError("boom")
            return {"validity": "有效", "validity_reason": "客户表达购车意向", "intent_level": "高意向", "intent_reason": "主动询价"}
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=flaky):
            status, batch = self.api("POST", "/api/analyses", {"upload_id": upload["id"], "brand": "品牌 B"})
            self.assertEqual(status, 201)
            done = self.wait_batch(batch["id"])
        self.assertGreaterEqual(done["error_count"], 1)
        self.assertEqual(done["success_count"], 0)
        first_calls = calls["n"]
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=flaky):
            status, retried = self.api("POST", f"/api/analyses/{done['id']}/retry-failed")
            self.assertEqual(status, 200)
        self.assertEqual(retried["error_count"], 0)
        self.assertEqual(retried["success_count"], done["total_count"])
        # 只重试失败行：调用增量 == 失败条数，成功行不重复调用模型
        self.assertEqual(calls["n"] - first_calls, done["error_count"])

    def test_refresh_reads_database_without_llm(self):
        self.api("POST", "/api/quality-rules", self.rule_payload)
        self.api("POST", "/api/prompts", self.prompt_payload)
        upload = self.upload_export_xlsx([
            ["T1", "robot", "张三", "13800000001", "13800000001", "车型 A", 3, 60, "10086", "供应商",
             "2026-09-08 09:00", "2026-09-08 09:01", "已接通", "机器人: 你好\n客户: 想买车型 A",
             "a.wav", "b.wav", "", "", "意向待定", "任务A", "L001"],
        ])
        fixed = {"validity": "有效", "validity_reason": "r", "intent_level": "高意向", "intent_reason": "i"}
        batch = self.start_batch("品牌 B", upload["id"], fixed)
        # 结果与导出均直接读库，不再触发模型调用
        with mock.patch.object(llm_service, "analyze_conversation", side_effect=AssertionError("不应再调用模型")) as call:
            status, results = self.api("GET", f"/api/analyses/{batch['id']}/results")
            self.assertEqual(status, 200)
            content = self.download(f"/api/analyses/{batch['id']}/export")
            self.assertGreater(len(content), 1000)
            call.assert_not_called()

class BadcaseIntegrationTest(ExportIntegrationTest):
    """Badcase 闭环——人工标记 AI 判断错误。"""

    def _make_batch(self, original="意向待定"):
        self.api("POST", "/api/quality-rules", self.rule_payload)
        self.api("POST", "/api/prompts", self.prompt_payload)
        upload = self.upload_export_xlsx([
            ["T1", "robot", "张三", "13800000001", "13800000001", "车型 A", 3, 60, "10086", "供应商",
             "2026-09-08 09:00", "2026-09-08 09:01", "已接通", "机器人: 你好\n客户: 想买车型 A",
             "a.wav", "b.wav", "", "", original, "任务A", "L001"],
        ])
        fixed = {"validity": "有效", "validity_reason": "客户表达购车意向", "intent_level": "高意向", "intent_reason": "主动询价"}
        return self.start_batch("品牌 B", upload["id"], fixed)

    def test_mark_list_stats_upsert_unmark(self):
        batch = self._make_batch()
        status, marked = self.api("POST", f"/api/analyses/{batch['id']}/badcases", {
            "row_number": 1, "error_type": "意向判断错误",
            "correct_intent_level": "有意向", "reason": "客户实际想买车型 A",
        })
        self.assertEqual(status, 201)
        self.assertEqual(marked["row_number"], 1)
        self.assertEqual(marked["phone"], "13800000001")
        self.assertEqual(marked["original_intent_level"], "意向待定")
        self.assertEqual(marked["ai_intent_level"], "高意向")
        # 列表与统计
        status, items = self.api("GET", f"/api/analyses/{batch['id']}/badcases")
        self.assertEqual(status, 200)
        self.assertEqual(len(items), 1)
        status, stats = self.api("GET", f"/api/analyses/{batch['id']}/badcases/stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["by_type"]["意向判断错误"], 1)
        self.assertEqual(stats["by_type"]["其他"], 0)
        # 重复标记同一行 = 更新，不产生新记录
        status, updated = self.api("POST", f"/api/analyses/{batch['id']}/badcases", {
            "row_number": 1, "error_type": "流程错误",
        })
        self.assertEqual(status, 201)
        self.assertEqual(updated["error_type"], "流程错误")
        status, items = self.api("GET", f"/api/analyses/{batch['id']}/badcases")
        self.assertEqual(len(items), 1)
        # 取消标记
        status, _ = self.api("DELETE", f"/api/analyses/{batch['id']}/badcases/1")
        self.assertEqual(status, 204)
        status, items = self.api("GET", f"/api/analyses/{batch['id']}/badcases")
        self.assertEqual(len(items), 0)

    def test_mark_invalid_error_type(self):
        batch = self._make_batch()
        status, body = self.api("POST", f"/api/analyses/{batch['id']}/badcases", {
            "row_number": 1, "error_type": "随便写",
        })
        self.assertEqual(status, 400)
        self.assertIn("无效的错误类型", body["detail"])

    def test_export_badcases_xlsx(self):
        batch = self._make_batch()
        self.api("POST", f"/api/analyses/{batch['id']}/badcases", {
            "row_number": 1, "error_type": "意向判断错误",
            "correct_intent_level": "有意向", "reason": "有明确到店时间",
        })
        content = self.download(f"/api/analyses/{batch['id']}/badcases/export")
        frame = pd.read_excel(io.BytesIO(content))
        self.assertEqual(list(frame.columns), ["线索ID", "客户手机号", "原意向等级", "AI意向等级",
                                               "错误类型", "人工正确值", "错误原因", "标记时间"])
        self.assertEqual(len(frame), 1)
        self.assertEqual(frame.iloc[0]["错误类型"], "意向判断错误")
        self.assertEqual(frame.iloc[0]["人工正确值"], "有意向")
        self.assertEqual(frame.iloc[0]["线索ID"], "L001")

class LLMParseTest(unittest.TestCase):
    def test_parse_json_variants(self):
        self.assertEqual(llm_service.parse_json_response('{"validity":"有效"}')["validity"], "有效")
        self.assertEqual(llm_service.parse_json_response('```json\n{"validity":"无效"}\n```')["validity"], "无效")
        self.assertEqual(llm_service.parse_json_response('结果如下：\n{"validity":"有效","reason":"x"}')["validity"], "有效")
        with self.assertRaises(llm_service.LLMError):
            llm_service.parse_json_response("完全不是 JSON")

    def test_parse_openai_envelope(self):
        wrapper = ('{"id":"x","object":"chat.completion","choices":[{"index":0,"message":'
                   '{"role":"assistant","content":"{\\"validity\\":\\"有效\\",\\"validity_reason\\":\\"原因\\",'
                   '\\"intent_level\\":\\"高意向\\",\\"intent_reason\\":\\"依据\\"}"},"finish_reason":"stop"}]}')
        result = llm_service.parse_json_response(wrapper)
        self.assertEqual(result["validity"], "有效")
        self.assertEqual(result["intent_level"], "高意向")

    def test_analyze_conversation_extracts_envelope_content(self):
        envelope = json.dumps({"id":"x", "choices": [{"index": 0, "message": {
            "role": "assistant",
            "content": '{"validity":"有效","validity_reason":"r","intent_level":"高意向","intent_reason":"i"}',
        }}]})
        with mock.patch.object(llm_service.httpx, "post", return_value=mock.Mock(
                status_code=200, text=envelope)):
            result = llm_service.analyze_conversation("system", "user")
        self.assertEqual(result, {"validity":"有效", "validity_reason":"r", "intent_level":"高意向", "intent_reason":"i"})

    def test_normalize_result(self):
        raw = {"validity": 1, "validity_reason": "原" * 6000, "intent_level": "高意向", "intent_reason": "依据", "extra": "丢弃"}
        result = llm_service.normalize_result(raw)
        self.assertEqual(result["validity"], "1")
        self.assertEqual(len(result["validity_reason"]), 5000)
        self.assertEqual(result["intent_level"], "高意向")
        self.assertNotIn("extra", result)

if __name__ == "__main__":
    unittest.main()
