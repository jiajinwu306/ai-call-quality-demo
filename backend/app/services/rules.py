from app.core.database import connect
from app.schemas.rules import RuleInput

class RuleNotFound(Exception):
    pass

class DuplicateBrand(Exception):
    pass

def _row_to_dict(row) -> dict:
    data = dict(row)
    export_fields = []
    if (data.get("export_fields") or "").strip():
        try:
            import json
            parsed = json.loads(data["export_fields"])
            export_fields = parsed if isinstance(parsed, list) else []
        except Exception:
            export_fields = []
    data["export_fields"] = export_fields
    return data

def list_rules():
    with connect() as connection:
        return [_row_to_dict(row) for row in connection.execute(
            "SELECT * FROM quality_rules ORDER BY created_time DESC, id DESC"
        )]

def get_rule(rule_id: int):
    """Shared entry point for the future analysis module."""
    with connect() as connection:
        row = connection.execute("SELECT * FROM quality_rules WHERE id = ?", (rule_id,)).fetchone()
        if row is None:
            raise RuleNotFound()
        return _row_to_dict(row)

def get_rule_by_brand(brand: str):
    """Look up a brand's quality standard by its name (case-insensitive)."""
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM quality_rules WHERE trim(name) = ? COLLATE NOCASE",
            (brand,),
        ).fetchone()
        if row is None:
            raise RuleNotFound()
        return _row_to_dict(row)

def save_rule(payload: RuleInput, rule_id: int | None = None):
    with connect() as connection:
        # Serialize duplicate checks with writes, including concurrent requests.
        connection.execute("BEGIN IMMEDIATE")
        if rule_id is not None and connection.execute(
            "SELECT id FROM quality_rules WHERE id = ?", (rule_id,)
        ).fetchone() is None:
            raise RuleNotFound()
        duplicate = connection.execute(
            "SELECT id FROM quality_rules WHERE trim(name) = ? COLLATE NOCASE AND id != ?",
            (payload.name, rule_id if rule_id is not None else -1),
        ).fetchone()
        if duplicate:
            raise DuplicateBrand()
        values = (payload.name, payload.description, payload.validity_rules, payload.intent_rules, int(payload.enable_validity))
        if rule_id is None:
            cursor = connection.execute(
                "INSERT INTO quality_rules(name, description, validity_rules, intent_rules, enable_validity) VALUES (?, ?, ?, ?, ?)",
                values,
            )
            rule_id = cursor.lastrowid
        else:
            connection.execute(
                "UPDATE quality_rules SET name=?, description=?, validity_rules=?, intent_rules=?, enable_validity=? WHERE id=?",
                (*values, rule_id),
            )
        return _row_to_dict(connection.execute("SELECT * FROM quality_rules WHERE id=?", (rule_id,)).fetchone())

def delete_rule(rule_id: int):
    with connect() as connection:
        cursor = connection.execute("DELETE FROM quality_rules WHERE id = ?", (rule_id,))
        if cursor.rowcount == 0:
            raise RuleNotFound()
