import logging
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.schemas.analyses import AnalysisStart, BatchOutput, OptionsOutput, ResultOutput
from app.services import analysis_service, export_service
from app.services.rules import RuleNotFound

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/analyses", tags=["AI分析"])

@router.get("/options", response_model=OptionsOutput)
def analysis_options():
    return analysis_service.get_options()

@router.post("", response_model=BatchOutput, status_code=201)
def start_analysis(payload: AnalysisStart):
    try:
        return analysis_service.start_analysis(payload.upload_id, payload.brand)
    except analysis_service.UploadNotFound as error:
        raise HTTPException(status_code=400, detail=str(error))
    except RuleNotFound:
        raise HTTPException(
            status_code=400,
            detail=f"该品牌「{payload.brand}」还没有质检标准，请先在「质检标准管理」中创建。",
        )
    except analysis_service.PromptNotReady:
        raise HTTPException(
            status_code=400,
            detail=f"该品牌「{payload.brand}」没有启用中的 Prompt，请先在「Prompt管理」中创建并启用。",
        )
    except analysis_service.ApiNotConfigured as error:
        raise HTTPException(status_code=400, detail=str(error))

@router.get("", response_model=list[BatchOutput])
def list_batches():
    return analysis_service.list_batches()

@router.get("/{batch_id}", response_model=BatchOutput)
def get_batch(batch_id: int):
    try:
        return analysis_service.get_batch(batch_id)
    except analysis_service.AnalysisError as error:
        raise HTTPException(status_code=404, detail=str(error))

@router.get("/{batch_id}/results", response_model=list[ResultOutput])
def get_results(batch_id: int, only_mismatch: bool = False):
    try:
        return analysis_service.get_results(batch_id, only_mismatch=only_mismatch)
    except analysis_service.AnalysisError as error:
        raise HTTPException(status_code=404, detail=str(error))

@router.get("/{batch_id}/export")
def export_results(batch_id: int):
    """按品牌字段配置导出 AI 质检结果 Excel（直接读库，不调用大模型）。

    除返回文件流供浏览器下载外，同时把文件保存到项目 exports 目录，
    并在 X-Saved-Path 响应头中给出本地完整路径（URL 编码），
    避免内置浏览器下载不可靠时用户找不到文件。
    """
    try:
        buffer, file_name = export_service.build_export_xlsx(batch_id)
    except analysis_service.AnalysisError as error:
        raise HTTPException(status_code=404, detail=str(error))
    try:
        export_dir = Path(__file__).resolve().parents[3] / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        saved_path = export_dir / file_name
        saved_path.write_bytes(buffer.getvalue())
        saved_header = quote(str(saved_path))
    except Exception as error:  # 保存失败不影响下载本身
        logger.warning("导出文件保存到本地失败: %s", error)
        saved_header = ""
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file_name)}",
            "X-Saved-Path": saved_header,
        },
    )

@router.post("/{batch_id}/retry-failed", response_model=BatchOutput)
def retry_failed(batch_id: int):
    """只重新分析该批次中失败的记录；成功记录不重复调用模型。"""
    try:
        return analysis_service.retry_failed(batch_id)
    except analysis_service.AnalysisError as error:
        raise HTTPException(status_code=400, detail=str(error))
