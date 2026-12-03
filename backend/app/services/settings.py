"""System settings stored in the local database.

Currently only the AI analysis connection is configurable:
- api_base_url: OpenAI-compatible API endpoint, e.g. https://api.deepseek.com
- api_key:     API key
- api_model:   model name, e.g. deepseek-chat
"""
from app.core.database import connect

DEFAULT_KEYS = ("api_base_url", "api_key", "api_model")

def get_all():
    with connect() as connection:
        rows = connection.execute("SELECT key, value FROM app_settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

def get(key: str, default: str = ""):
    return get_all().get(key, default)

def set_many(values: dict):
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for key, value in values.items():
            connection.execute(
                "INSERT INTO app_settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

def configured():
    settings = get_all()
    return bool((settings.get("api_base_url") or "").strip()
                and (settings.get("api_key") or "").strip()
                and (settings.get("api_model") or "").strip())
