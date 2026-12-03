import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
APP_NAME = "AI外呼智能质检辅助工具"
DATABASE_PATH = Path(os.getenv("QUALITY_DATABASE_PATH", str(PROJECT_ROOT / "backend/data/quality.db"))).expanduser().resolve()
FRONTEND_PATH = PROJECT_ROOT / "frontend"
LLM_API_BASE = os.getenv("LLM_API_BASE", "").strip()
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_MODEL = os.getenv("LLM_MODEL", "").strip()
