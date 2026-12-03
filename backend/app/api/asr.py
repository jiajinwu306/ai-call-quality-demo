from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.services import asr_service
from app.services.analysis_service import AnalysisError

router = APIRouter(prefix="/asr", tags=["ASR一致性检测"])


@router.get("/{analysis_batch_id}")
def asr_status(analysis_batch_id: int):
    batch = asr_service.get_asr_batch(analysis_batch_id)
    summary = asr_service.summarize_asr(analysis_batch_id)
    return {"batch": batch, "summary": summary}


@router.post("/{analysis_batch_id}/start")
def asr_start(analysis_batch_id: int):
    try:
        return asr_service.start_asr_for_batch(analysis_batch_id)
    except asr_service.AsrError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/{analysis_batch_id}/results")
def asr_results(analysis_batch_id: int, only_abnormal: bool = False,
               badcase_only: bool = False, risk_type: str = "",
               risk_result: str = ""):
    return asr_service.get_asr_results(analysis_batch_id, only_abnormal=only_abnormal,
                                      badcase_only=badcase_only, risk_type=risk_type,
                                      risk_result=risk_result)


@router.get("/{analysis_batch_id}/export")
def asr_export(analysis_batch_id: int):
    try:
        buffer, file_name = asr_service.build_asr_export_xlsx(analysis_batch_id)
    except AnalysisError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    from urllib.parse import quote
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(file_name)}"},
    )
