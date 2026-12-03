import logging
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.schemas.badcases import BadcaseInput, BadcaseOutput, BadcaseStatsOutput
from app.services import badcase_service
from app.services.analysis_service import AnalysisError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analyses/{batch_id}/badcases", tags=["Badcase闭环"])

@router.get("", response_model=list[BadcaseOutput])
def list_badcases(batch_id: int):
    return badcase_service.list_badcases(batch_id)

@router.get("/stats", response_model=BadcaseStatsOutput)
def badcase_stats(batch_id: int):
    return badcase_service.badcase_stats(batch_id)

@router.post("", response_model=BadcaseOutput, status_code=201)
def mark_badcase(batch_id: int, payload: BadcaseInput):
    try:
        return badcase_service.mark_badcase(
            batch_id, payload.row_number, payload.error_type,
            payload.correct_intent_level, payload.reason,
        )
    except AnalysisError as error:
        raise HTTPException(status_code=400, detail=str(error))

@router.delete("/{row_number}", status_code=204)
def unmark_badcase(batch_id: int, row_number: int):
    badcase_service.unmark_badcase(batch_id, row_number)
    return None

@router.get("/export")
def export_badcases(batch_id: int):
    """导出 Badcase 清单 Excel；同时保存到本地 exports 目录并返回 X-Saved-Path。"""
    try:
        buffer, file_name = badcase_service.export_badcases_xlsx(batch_id)
    except AnalysisError as error:
        raise HTTPException(status_code=404, detail=str(error))
    try:
        export_dir = Path(__file__).resolve().parents[3] / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        saved_path = export_dir / file_name
        saved_path.write_bytes(buffer.getvalue())
        saved_header = quote(str(saved_path))
    except Exception as error:
        logger.warning("Badcase 导出文件保存到本地失败: %s", error)
        saved_header = ""
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file_name)}",
            "X-Saved-Path": saved_header,
        },
    )
