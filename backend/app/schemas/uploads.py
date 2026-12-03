from pydantic import BaseModel

class ConversationRow(BaseModel):
    row_number: int
    content: str
    intent_level: str = ""
    lead_id: str = ""
    phone: str = ""

class UploadSummary(BaseModel):
    id: int
    file_name: str
    row_count: int
    created_time: str

class UploadDetail(UploadSummary):
    rows: list[ConversationRow]
