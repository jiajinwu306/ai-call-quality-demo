import os
import sqlite3
import time
from contextlib import contextmanager
from app.core.config import DATABASE_PATH


_RETRYABLE_SQLITE_ERRORS = ("readonly", "locked", "busy")


class _RetryingConnection(sqlite3.Connection):
    """Retry transient SQLite lock/read-only errors on individual operations."""

    def _run(self, operation):
        last_error = None
        for attempt in range(5):
            try:
                return operation()
            except sqlite3.OperationalError as error:
                message = str(error).lower()
                last_error = error
                if attempt == 4 or not any(word in message for word in _RETRYABLE_SQLITE_ERRORS):
                    raise
                time.sleep(0.05 * (attempt + 1))
        if last_error is not None:
            raise last_error

    def execute(self, sql, parameters=()):
        return self._run(lambda: sqlite3.Connection.execute(self, sql, parameters))

    def executemany(self, sql, seq_of_parameters):
        return self._run(lambda: sqlite3.Connection.executemany(self, sql, seq_of_parameters))

    def commit(self):
        return self._run(lambda: sqlite3.Connection.commit(self))


@contextmanager
def connect(path=None):
    """Open a short-lived SQLite connection with bounded retries."""
    connection = sqlite3.connect(path or DATABASE_PATH, timeout=10, factory=_RetryingConnection)
    connection.row_factory = sqlite3.Row
    try:
        # busy_timeout 让并发写操作等待锁释放，避免瞬时竞争直接失败。
        # WAL 是数据库级持久设置，只在初始化时切换，避免每个新连接重复执行 journal_mode。
        connection.execute("PRAGMA busy_timeout = 30000")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

def _table_columns(connection, table):
    return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}

def initialize_database(path=None):
    """Create or upgrade all tables in place, without replacing user data."""
    path = path or DATABASE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as connection:
        if os.getenv("QUALITY_SQLITE_WAL", "1") != "0":
            connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS quality_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        for column in ("validity_rules", "intent_rules"):
            if column not in _table_columns(connection, "quality_rules"):
                connection.execute(f"ALTER TABLE quality_rules ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        for column in ("enable_validity", "export_fields"):
            if column not in _table_columns(connection, "quality_rules"):
                if column == "enable_validity":
                    connection.execute(f"ALTER TABLE quality_rules ADD COLUMN {column} INTEGER NOT NULL DEFAULT 1")
                else:
                    connection.execute(f"ALTER TABLE quality_rules ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            )
        """)
        # Create the current analysis schema
        # tables (which were never used by any API). Detect by the missing
        # brand column and rebuild the empty leftovers.
        existing = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('analysis_batches', 'analysis_results')"
        ).fetchall()
        if existing and "brand" not in _table_columns(connection, "analysis_batches"):
            connection.execute("DROP TABLE IF EXISTS analysis_results")
            connection.execute("DROP TABLE IF EXISTS analysis_batches")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS analysis_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brand TEXT NOT NULL,
                prompt_id INTEGER NOT NULL,
                prompt_version TEXT NOT NULL,
                quality_rule_id INTEGER NOT NULL,
                upload_id INTEGER NOT NULL,
                total_count INTEGER NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'processing',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS analysis_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                row_number INTEGER NOT NULL,
                conversation TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                validity TEXT NOT NULL DEFAULT '',
                validity_reason TEXT NOT NULL DEFAULT '',
                intent_level TEXT NOT NULL DEFAULT '',
                intent_reason TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                prompt_version TEXT NOT NULL DEFAULT '',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS idx_analysis_results_batch ON analysis_results(batch_id)")
        if "prompt_version" not in _table_columns(connection, "analysis_results"):
            connection.execute("ALTER TABLE analysis_results ADD COLUMN prompt_version TEXT NOT NULL DEFAULT ''")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS conversation_uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_name TEXT NOT NULL,
                row_count INTEGER NOT NULL DEFAULT 0,
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                upload_id INTEGER NOT NULL,
                row_number INTEGER NOT NULL,
                content TEXT NOT NULL,
                lead_id TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS idx_conversations_upload ON conversations(upload_id)")
        for column in ("intent_level", "lead_id", "phone", "status"):
            if column not in _table_columns(connection, "conversations"):
                connection.execute(f"ALTER TABLE conversations ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        if "raw_json" not in _table_columns(connection, "conversations"):
            connection.execute("ALTER TABLE conversations ADD COLUMN raw_json TEXT NOT NULL DEFAULT ''")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS prompts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                brand TEXT NOT NULL,
                name TEXT NOT NULL,
                version TEXT NOT NULL,
                system_prompt TEXT NOT NULL,
                user_prompt TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'enabled',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_prompts_brand_version ON prompts(brand, version)")
        # Badcase 闭环（轻量版）——人工标记 AI 判断错误，沉淀为优化数据。
        connection.execute("""
            CREATE TABLE IF NOT EXISTS badcases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                row_number INTEGER NOT NULL,
                error_type TEXT NOT NULL,
                correct_intent_level TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(batch_id, row_number)
            )
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS idx_badcases_batch ON badcases(batch_id)")

        # ASR / 对话一致性风险检测 —— 完全独立于意向分析模块。
        # prompts 表加 prompt_type 区分意向 Prompt 与 ASR 一致性 Prompt（默认 intent）。
        if "prompt_type" not in _table_columns(connection, "prompts"):
            connection.execute("ALTER TABLE prompts ADD COLUMN prompt_type TEXT NOT NULL DEFAULT 'intent'")
        # 唯一索引按 (brand, prompt_type, version)，避免不同类型 Prompt 版本号冲突。
        connection.execute("DROP INDEX IF EXISTS idx_prompts_brand_version")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_prompts_brand_type_version "
            "ON prompts(brand, prompt_type, version)"
        )
        connection.execute("""
            CREATE TABLE IF NOT EXISTS asr_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                analysis_batch_id INTEGER NOT NULL,
                brand TEXT NOT NULL,
                prompt_id INTEGER NOT NULL,
                prompt_version TEXT NOT NULL,
                total_count INTEGER NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS asr_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asr_batch_id INTEGER NOT NULL,
                row_number INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                asr_risk_result TEXT NOT NULL DEFAULT '',
                asr_is_badcase INTEGER NOT NULL DEFAULT 0,
                asr_risk_type TEXT NOT NULL DEFAULT '',
                asr_risk_entity TEXT NOT NULL DEFAULT '',
                asr_customer_expression TEXT NOT NULL DEFAULT '',
                asr_robot_understanding TEXT NOT NULL DEFAULT '',
                asr_correction_occurred INTEGER NOT NULL DEFAULT 0,
                asr_correction_description TEXT NOT NULL DEFAULT '',
                asr_impact_occurred INTEGER NOT NULL DEFAULT 0,
                asr_impact_description TEXT NOT NULL DEFAULT '',
                asr_need_audio_check INTEGER NOT NULL DEFAULT 0,
                asr_reason TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                asr_prompt_version TEXT NOT NULL DEFAULT '',
                created_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute("CREATE INDEX IF NOT EXISTS idx_asr_results_batch ON asr_results(asr_batch_id)")
