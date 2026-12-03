import sqlite3
from fastapi import APIRouter, HTTPException
from app.services.health import get_health

router = APIRouter()

@router.get("/health", tags=["health"])
def health():
    try:
        return get_health()
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="数据库暂不可用")
