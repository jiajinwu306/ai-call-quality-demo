"""Prompt management with immutable version history.

One prompt per brand; editing a prompt's content always saves a NEW version so
every analysis can be traced back to the exact prompt version that produced it.
Only one version per brand can be enabled (使用中) at a time.
"""
from app.core.database import connect
from app.schemas.prompts import PromptInput

class PromptNotFound(Exception):
    pass

class DuplicateBrandPrompt(Exception):
    pass

class DuplicateVersion(Exception):
    pass

def _row_to_dict(row):
    return dict(row)

def list_prompts():
    """Current version per brand: the enabled one, else the latest one."""
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM prompts ORDER BY brand, status = 'enabled' DESC, id DESC"
        ).fetchall()
        seen = set()
        result = []
        for row in rows:
            if row["brand"] in seen:
                continue
            seen.add(row["brand"])
            result.append(_row_to_dict(row))
        return result

def get_prompt(prompt_id: int):
    with connect() as connection:
        row = connection.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,)).fetchone()
        if row is None:
            raise PromptNotFound()
        return _row_to_dict(row)

def get_enabled_prompt(brand: str):
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM prompts WHERE trim(brand) = ? COLLATE NOCASE AND status = 'enabled' "
            "AND prompt_type = 'intent' "
            "ORDER BY id DESC LIMIT 1",
            (brand,),
        ).fetchone()
        return _row_to_dict(row) if row else None

def latest_version(prompt_id: int):
    """Version label of the newest version of the prompt owning prompt_id."""
    with connect() as connection:
        row = connection.execute(
            "SELECT brand FROM prompts WHERE id = ?", (prompt_id,)
        ).fetchone()
        if row is None:
            raise PromptNotFound()
        latest = connection.execute(
            "SELECT version FROM prompts WHERE trim(brand) = ? COLLATE NOCASE ORDER BY id DESC LIMIT 1",
            (row["brand"],),
        ).fetchone()
        return latest["version"] if latest else None

def create_prompt(payload: PromptInput) -> dict:
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id FROM prompts WHERE trim(brand) = ? COLLATE NOCASE LIMIT 1",
            (payload.brand,),
        ).fetchone()
        if existing:
            raise DuplicateBrandPrompt()
        cursor = connection.execute(
            "INSERT INTO prompts(brand, name, version, system_prompt, user_prompt) VALUES (?, ?, ?, ?, ?)",
            (payload.brand, payload.name, payload.version, payload.system_prompt, payload.user_prompt),
        )
        return _row_to_dict(connection.execute(
            "SELECT * FROM prompts WHERE id = ?", (cursor.lastrowid,)
        ).fetchone())

def save_new_version(prompt_id: int, payload: PromptInput) -> dict:
    """Save edited content as a new version; disables the previous versions."""
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT * FROM prompts WHERE id = ?", (prompt_id,)
        ).fetchone()
        if current is None:
            raise PromptNotFound()
        duplicate = connection.execute(
            "SELECT id FROM prompts WHERE trim(brand) = ? COLLATE NOCASE AND trim(version) = ? COLLATE NOCASE",
            (payload.brand, payload.version),
        ).fetchone()
        if duplicate:
            raise DuplicateVersion()
        connection.execute("UPDATE prompts SET status = 'disabled' WHERE trim(brand) = ? COLLATE NOCASE", (payload.brand,))
        cursor = connection.execute(
            "INSERT INTO prompts(brand, name, version, system_prompt, user_prompt) VALUES (?, ?, ?, ?, ?)",
            (payload.brand, payload.name, payload.version, payload.system_prompt, payload.user_prompt),
        )
        return _row_to_dict(connection.execute(
            "SELECT * FROM prompts WHERE id = ?", (cursor.lastrowid,)
        ).fetchone())

def set_status(prompt_id: int, status: str) -> dict:
    """Enable or disable a version. Enabling disables other versions of the brand."""
    if status not in ("enabled", "disabled"):
        raise ValueError("状态只能是 enabled 或 disabled。")
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,)).fetchone()
        if row is None:
            raise PromptNotFound()
        if status == "enabled":
            connection.execute(
                "UPDATE prompts SET status = 'disabled' WHERE trim(brand) = ? COLLATE NOCASE",
                (row["brand"],),
            )
        connection.execute("UPDATE prompts SET status = ?, updated_time = CURRENT_TIMESTAMP WHERE id = ?", (status, prompt_id))
        return _row_to_dict(connection.execute("SELECT * FROM prompts WHERE id = ?", (prompt_id,)).fetchone())
