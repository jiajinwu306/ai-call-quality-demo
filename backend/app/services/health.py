from app.core.database import connect

def get_health():
    with connect() as connection:
        connection.execute("SELECT 1 FROM quality_rules LIMIT 1")
    return {"status": "ok", "database": "ok"}
