from pydantic import BaseModel, ConfigDict, Field

class AnalysisStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upload_id: int = Field(gt=0, description="上传批次 ID")
    brand: str = Field(min_length=1, max_length=100, description="品牌名称")

class BatchOutput(BaseModel):
    id: int
    brand: str
    prompt_id: int
    prompt_version: str
    quality_rule_id: int
    upload_id: int
    total_count: int
    success_count: int
    error_count: int
    status: str
    created_time: str

class ResultOutput(BaseModel):
    id: int
    batch_id: int
    row_number: int
    conversation: str
    status: str
    validity: str
    validity_reason: str
    intent_level: str
    intent_reason: str
    error_message: str
    prompt_version: str = ""
    lead_id: str = ""
    phone: str = ""
    original_intent_level: str = ""
    created_time: str

class BrandOption(BaseModel):
    brand: str
    prompt_name: str = ""
    prompt_version: str = ""
    prompt_ready: bool = False
    enable_validity: bool = True
    export_fields: list[str] = []

class OptionsOutput(BaseModel):
    llm_configured: bool
    llm_model: str
    brands: list[BrandOption]
