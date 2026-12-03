"""Run with: .venv/Scripts/python.exe -m unittest discover -s backend/tests -v"""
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

import pandas as pd

os.environ["QUALITY_SQLITE_WAL"] = "0"

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

class UploadsIntegrationTest(unittest.TestCase):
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

    @staticmethod
    def make_xlsx(values):
        buffer = io.BytesIO()
        pd.DataFrame({0: values}).to_excel(buffer, index=False, header=False, engine="openpyxl")
        return buffer.getvalue()

    @staticmethod
    def make_export_xlsx(rows):
        headers = ["通话ID","机器人","客户姓名","呼叫号码","联系电话","意向车型","振铃时长","通话时长",
                   "主叫号码","供应商","开始时间","结束时间","通话状态","对话内容","振铃录音链接",
                   "通话录音链接","振铃提示音asr","小结","意向等级","任务名称","线索ID"]
        buffer = io.BytesIO()
        pd.DataFrame(rows, columns=headers).to_excel(buffer, index=False, engine="openpyxl")
        return buffer.getvalue()

    def upload(self, file_name="通话记录.xlsx", content=None, values=None):
        if content is None:
            content = self.make_xlsx(values if values is not None else [])
        boundary = "----testboundary9f8a"
        head = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{file_name}\"\r\n"
            f"Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
        ).encode()
        tail = f"\r\n--{boundary}--\r\n".encode()
        request = urllib.request.Request(
            self.base + "/api/uploads", data=head + content + tail, method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        try:
            response = urllib.request.urlopen(request, timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            return response.status, json.loads(body) if body else None

    def latest(self):
        with urllib.request.urlopen(self.base + "/api/uploads/latest", timeout=15) as response:
            return response.status, json.loads(response.read())

    def test_upload_and_parse_multiline(self):
        values = ["机器人：\n您好，请问最近有购车计划吗？\n\n客户：\n暂时看看。",
                  "机器人：\n您现在方便接听吗？\n客户：\n方便。"]
        status, summary = self.upload(values=values)
        self.assertEqual(status, 201)
        self.assertEqual(summary["row_count"], 2)
        self.assertEqual(summary["file_name"], "通话记录.xlsx")
        status, detail = self.latest()
        self.assertEqual(status, 200)
        self.assertEqual([row["row_number"] for row in detail["rows"]], [1, 2])
        self.assertEqual(detail["rows"][0]["content"], values[0])
        self.assertIn("\n", detail["rows"][0]["content"])

    def test_upload_skips_header_and_empty_rows(self):
        values = ["对话内容", "", "第一条记录", None, "第三条记录"]
        status, summary = self.upload(values=values)
        self.assertEqual(status, 201)
        self.assertEqual(summary["row_count"], 2)
        status, detail = self.latest()
        contents = [row["content"] for row in detail["rows"]]
        self.assertEqual(contents, ["第一条记录", "第三条记录"])

    def test_upload_rejects_non_xlsx(self):
        status, body = self.upload(file_name="通话记录.txt", content=b"plain text")
        self.assertEqual(status, 422)
        self.assertIn(".xlsx", body["detail"])

    def test_upload_rejects_corrupt_and_empty(self):
        status, body = self.upload(content=b"not an excel file at all")
        self.assertEqual(status, 422)
        self.assertIn("无法读取", body["detail"])
        status, body = self.upload(values=["对话内容"])
        self.assertEqual(status, 422)
        self.assertIn("未在文件中找到", body["detail"])

    def test_latest_reflects_most_recent_upload(self):
        self.upload(values=["第一份"])
        status, detail = self.latest()
        self.assertEqual([row["content"] for row in detail["rows"]], ["第一份"])
        self.upload(file_name="第二次.xlsx", values=["第二份通话", "第三份通话"])
        status, detail = self.latest()
        self.assertEqual(detail["file_name"], "第二次.xlsx")
        self.assertEqual([row["content"] for row in detail["rows"]], ["第二份通话", "第三份通话"])

    def test_real_export_format_columns(self):
        rows = [
            {"通话ID":"id-001", "意向车型":"车型 A", "联系电话":"13800000001", "线索ID":"LEAD-001",
             "对话内容":"顾问: 喂您好\n顾问: 这里是示例品牌客服中心。\n客户: 我了解一下。", "意向等级":"意向待定"},
            {"通话ID":"id-002", "意向车型":"车型 A", "联系电话":"13800000002", "线索ID":"LEAD-002",
             "对话内容":"顾问: 您好\n客户: 不考虑，谢谢。", "意向等级":"无意向"},
        ]
        status, summary = self.upload(file_name="通话列表导出表.xlsx", content=self.make_export_xlsx(rows))
        self.assertEqual(status, 201)
        self.assertEqual(summary["row_count"], 2)
        status, detail = self.latest()
        self.assertEqual([row["content"] for row in detail["rows"]], [rows[0]["对话内容"], rows[1]["对话内容"]])
        self.assertEqual([row["intent_level"] for row in detail["rows"]], ["意向待定", "无意向"])
        self.assertEqual([row["lead_id"] for row in detail["rows"]], ["LEAD-001", "LEAD-002"])
        self.assertEqual([row["phone"] for row in detail["rows"]], ["13800000001", "13800000002"])
        self.assertIn("\n", detail["rows"][0]["content"])

    def test_intent_level_optional(self):
        rows = [{"对话内容": "机器人：你好"}, {"对话内容": "客户：再见"}]
        status, summary = self.upload(content=self.make_export_xlsx(rows))
        self.assertEqual(status, 201)
        self.assertEqual(summary["row_count"], 2)
        status, detail = self.latest()
        self.assertEqual([row["intent_level"] for row in detail["rows"]], ["", ""])

    def test_static_and_health(self):
        with urllib.request.urlopen(self.base + "/api/health") as response:
            self.assertEqual(response.status, 200)
        for route in ("/", "/analysis.js"):
            with urllib.request.urlopen(self.base + route) as response:
                self.assertEqual(response.status, 200)

if __name__ == "__main__":
    unittest.main()
