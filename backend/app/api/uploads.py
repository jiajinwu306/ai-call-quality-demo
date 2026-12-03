from fastapi import APIRouter, File, HTTPException, UploadFile

from app.schemas.uploads import UploadDetail, UploadSummary
from app.services import uploads

router = APIRouter(prefix="/uploads", tags=["通话记录上传"])

@router.post("", response_model=UploadSummary, status_code=201)
def create_upload(file: UploadFile = File(...)):
    file_name = file.filename or ""
    if not file_name.lower().endswith(".xlsx"):
        raise HTTPException(status_code=422, detail="仅支持 .xlsx 格式的文件。")
    content = file.file.read()
    try:
        records = uploads.parse_conversation_file(content, file_name)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    return uploads.store_upload(file_name, records)

@router.get("/latest", response_model=UploadDetail | None)
def latest_upload():
    """The most recent upload, including its records (null when none yet)."""
    return uploads.get_latest_upload()
