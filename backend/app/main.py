import logging
import sqlite3
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from app.api.analyses import router as analyses_router
from app.api.asr import router as asr_router
from app.api.badcases import router as badcases_router
from app.api.health import router as health_router
from app.api.prompts import router as prompts_router
from app.api.rules import router as rules_router
from app.api.uploads import router as uploads_router
from app.core.config import APP_NAME, FRONTEND_PATH
from app.core.database import initialize_database
from app.services import analysis_service
from app.services.prompt_service import DuplicateBrandPrompt, DuplicateVersion, PromptNotFound
from app.services.rules import DuplicateBrand, RuleNotFound

@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    analysis_service.recover_interrupted()
    yield

app = FastAPI(title=APP_NAME, version="1.0.0-demo", lifespan=lifespan)

@app.exception_handler(RuleNotFound)
async def missing_rule(request: Request, exc: RuleNotFound):
    return JSONResponse(status_code=404, content={"detail": "该标准不存在或已被删除，请刷新列表。"})

@app.exception_handler(DuplicateBrand)
async def duplicate_brand(request: Request, exc: DuplicateBrand):
    return JSONResponse(status_code=409, content={"detail": "该品牌已有标准，请编辑已有标准或使用不同的品牌名称。"})

@app.exception_handler(PromptNotFound)
async def missing_prompt(request: Request, exc: PromptNotFound):
    return JSONResponse(status_code=404, content={"detail": "该 Prompt 不存在或已被删除，请刷新列表。"})

@app.exception_handler(DuplicateBrandPrompt)
async def duplicate_brand_prompt(request: Request, exc: DuplicateBrandPrompt):
    return JSONResponse(status_code=409, content={"detail": "该品牌已有 Prompt，请编辑现有 Prompt 以生成新版本。"})

@app.exception_handler(DuplicateVersion)
async def duplicate_version(request: Request, exc: DuplicateVersion):
    return JSONResponse(status_code=409, content={"detail": "该品牌已存在此版本号，请更换版本号。"})

@app.exception_handler(sqlite3.Error)
async def database_error(request: Request, exc: sqlite3.Error):
    logging.getLogger(__name__).error("Database operation failed", exc_info=exc)
    return JSONResponse(status_code=503, content={"detail": "数据库暂不可用，请稍后重试。"})

app.include_router(health_router, prefix="/api")
app.include_router(rules_router, prefix="/api")
app.include_router(uploads_router, prefix="/api")
app.include_router(prompts_router, prefix="/api")
app.include_router(analyses_router, prefix="/api")
app.include_router(asr_router, prefix="/api")
app.include_router(badcases_router, prefix="/api")
app.mount("/", StaticFiles(directory=FRONTEND_PATH, html=True), name="frontend")
