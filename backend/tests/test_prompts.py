"""Run with: .venv/Scripts/python.exe -m unittest discover -s backend/tests -v"""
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

os.environ["QUALITY_SQLITE_WAL"] = "0"

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

class PromptsIntegrationTest(unittest.TestCase):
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

    def setUp(self):
        from app.core.database import connect
        with connect(self.database) as connection:
            connection.execute("DELETE FROM prompts")

    def api(self, method="GET", path="/api/prompts", payload=None):
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Content-Type":"application/json"}, method=method,
        )
        try:
            response = urllib.request.urlopen(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            return response.status, json.loads(body) if body else None

    def payload(self, brand="品牌 B", version="V1.0"):
        return dict(brand=brand, name=brand + "质检Prompt", version=version,
                    system_prompt="你是一名{{brand}}汽车销售AI质检专家。",
                    user_prompt="请按质检标准分析：\n{{quality_rule}}\n\n通话：\n{{conversation}}\n请输出JSON。")

    def test_create_and_list(self):
        status, prompt = self.api("POST", payload=self.payload())
        self.assertEqual(status, 201)
        self.assertEqual(prompt["status"], "enabled")
        self.assertEqual(prompt["brand"], "品牌 B")
        status, prompts = self.api()
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0]["version"], "V1.0")

    def test_duplicate_brand_rejected(self):
        self.assertEqual(self.api("POST", payload=self.payload())[0], 201)
        self.assertEqual(self.api("POST", payload=self.payload("品牌 B", "V2.0"))[0], 409)

    def test_edit_creates_new_version_and_disables_old(self):
        status, first = self.api("POST", payload=self.payload())
        self.assertEqual(status, 201)
        status, second = self.api("PUT", "/api/prompts/" + str(first["id"]), self.payload("品牌 B", "V1.1"))
        self.assertEqual(status, 201)
        self.assertEqual(second["version"], "V1.1")
        self.assertEqual(second["status"], "enabled")
        status, prompts = self.api()
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0]["version"], "V1.1")
        status, old = self.api(path="/api/prompts/" + str(first["id"]))
        self.assertEqual(old["status"], "disabled")

    def test_same_version_edit_rejected(self):
        status, first = self.api("POST", payload=self.payload())
        self.assertEqual(status, 201)
        self.assertEqual(self.api("PUT", "/api/prompts/" + str(first["id"]), self.payload("品牌 B", "V1.0"))[0], 409)

    def test_status_toggle(self):
        status, first = self.api("POST", payload=self.payload())
        self.assertEqual(status, 201)
        status, disabled = self.api("PUT", "/api/prompts/" + str(first["id"]) + "/status", {"status": "disabled"})
        self.assertEqual(status, 200)
        self.assertEqual(disabled["status"], "disabled")
        status, second = self.api("PUT", "/api/prompts/" + str(first["id"]), self.payload("品牌 B", "V1.1"))
        self.assertEqual(status, 201)
        # Re-enabling V1.0 disables V1.1
        status, enabled = self.api("PUT", "/api/prompts/" + str(first["id"]) + "/status", {"status": "enabled"})
        self.assertEqual(enabled["status"], "enabled")
        status, prompts = self.api()
        self.assertEqual(prompts[0]["version"], "V1.0")
        status, other = self.api(path="/api/prompts/" + str(second["id"]))
        self.assertEqual(other["status"], "disabled")

    def test_get_prompt_and_validation(self):
        status, prompt = self.api("POST", payload=self.payload())
        self.assertEqual(status, 201)
        status, detail = self.api(path="/api/prompts/" + str(prompt["id"]))
        self.assertEqual(detail["user_prompt"], self.payload()["user_prompt"])
        for field in ("brand", "name", "version", "system_prompt", "user_prompt"):
            payload = self.payload()
            payload[field] = "   "
            self.assertEqual(self.api("POST", payload=payload)[0], 422)
        self.assertEqual(self.api(path="/api/prompts/999999")[0], 404)
        self.assertEqual(self.api("PUT", "/api/prompts/999999", self.payload())[0], 404)

if __name__ == "__main__":
    unittest.main()
