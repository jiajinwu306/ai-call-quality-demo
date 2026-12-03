"""Run with: .venv/Scripts/python.exe -m unittest discover -s backend/tests -v"""
import concurrent.futures
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

os.environ["QUALITY_SQLITE_WAL"] = "0"

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from app.core.database import initialize_database, connect

class RulesIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import threading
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
        # Only the disposable test database is cleared.
        with connect(self.database) as connection:
            connection.execute("DELETE FROM quality_rules")

    def api(self, method="GET", path="/api/quality-rules", payload=None):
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

    def payload(self, name="验证品牌"):
        return dict(name=name, description="规则描述\n第二行", validity_rules="有效：测试条件\n无效：测试条件", intent_rules="高意向：测试条件")

    def test_crud_and_persistence(self):
        status, rule = self.api("POST", payload=self.payload())
        self.assertEqual(status, 201)
        self.assertTrue(rule["created_time"])
        path = "/api/quality-rules/" + str(rule["id"])
        self.assertEqual(self.api(path=path)[1], rule)
        self.assertEqual(len(self.api()[1]), 1)
        changed = self.payload("新品牌")
        changed["intent_rules"] = "修改后的意向标准"
        status, updated = self.api("PUT", path, changed)
        self.assertEqual(status, 200)
        self.assertEqual(updated["created_time"], rule["created_time"])
        with connect(self.database) as connection:
            stored = connection.execute("SELECT name, intent_rules FROM quality_rules").fetchone()
        self.assertEqual(tuple(stored), ("新品牌", "修改后的意向标准"))
        self.assertEqual(self.api("DELETE", path), (204, None))
        self.assertEqual(self.api(path=path)[0], 404)
        self.assertEqual(self.api()[1], [])

    def test_empty_and_whitespace_validation(self):
        for field in ("name", "validity_rules", "intent_rules"):
            for value in ("", "   \n"):
                with self.subTest(field=field, value=value):
                    payload = self.payload()
                    payload[field] = value
                    self.assertEqual(self.api("POST", payload=payload)[0], 422)
        self.assertEqual(self.api()[1], [])

    def test_limits_and_unknown_fields(self):
        for field, length in (("name",101),("description",20001),("validity_rules",30001),("intent_rules",30001)):
            payload = self.payload()
            payload[field] = "字" * length
            self.assertEqual(self.api("POST", payload=payload)[0], 422)
        payload = self.payload()
        payload["unexpected"] = "x"
        self.assertEqual(self.api("POST", payload=payload)[0], 422)

    def test_duplicate_and_trim(self):
        status, first = self.api("POST", payload=self.payload("  示例品牌  "))
        self.assertEqual(status, 201)
        self.assertEqual(first["name"], "示例品牌")
        self.assertEqual(self.api("POST", payload=self.payload("示例品牌"))[0], 409)
        status, second = self.api("POST", payload=self.payload("品牌 B"))
        self.assertEqual(status, 201)
        self.assertEqual(self.api("PUT", "/api/quality-rules/" + str(second["id"]), self.payload("示例品牌"))[0], 409)
        self.assertEqual(self.api("PUT", "/api/quality-rules/" + str(first["id"]), self.payload("示例品牌"))[0], 200)

    def test_concurrent_duplicate(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.api("POST", payload=self.payload("同一品牌"))[0], range(2)))
        self.assertEqual(sorted(results), [201, 409])
        self.assertEqual(len(self.api()[1]), 1)

    def test_missing_rule(self):
        path = "/api/quality-rules/999999"
        for method, payload in (("GET",None),("PUT",self.payload()),("DELETE",None)):
            self.assertEqual(self.api(method, path, payload)[0], 404)

    def test_plain_text_and_multiline(self):
        payload = self.payload("<img src=x onerror=alert(1)>")
        payload["description"] = "quote ' ; DROP TABLE quality_rules; --\n第二行"
        status, rule = self.api("POST", payload=payload)
        self.assertEqual(status, 201)
        self.assertEqual(rule["description"], payload["description"])
        self.assertEqual(self.api()[1][0]["name"], payload["name"])

    def test_old_schema_migration(self):
        path = Path(self.temporary.name) / "old.db"
        with connect(path) as connection:
            connection.execute("CREATE TABLE quality_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            connection.execute("INSERT INTO quality_rules(name,description) VALUES ('旧品牌','原描述')")
        initialize_database(path)
        initialize_database(path)
        with connect(path) as connection:
            row = dict(connection.execute("SELECT * FROM quality_rules").fetchone())
        self.assertEqual(row["name"], "旧品牌")
        self.assertEqual(row["description"], "原描述")
        self.assertEqual(row["validity_rules"], "")
        self.assertEqual(row["intent_rules"], "")
        self.assertTrue(row["created_time"])

    def test_static_and_health(self):
        self.assertEqual(self.api(path="/api/health"), (200, {"status":"ok","database":"ok"}))
        for route in ("/","/app.js","/rules.js","/api.js","/styles.css"):
            with urllib.request.urlopen(self.base + route) as response:
                self.assertEqual(response.status, 200)

if __name__ == "__main__":
    unittest.main()
