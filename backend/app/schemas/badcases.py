from pydantic import BaseModel, ConfigDict, Field

class BadcaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row_number: int = Field(gt=0, description="结果表行号")
    error_type: str = Field(min_length=1, max_length=50, description="错误类型")
    correct_intent_level: str = Field(default="", max_length=50, description="人工认为的正确意向等级（可选）")
    reason: str = Field(default="", max_length=2000, description="错误原因/备注（可选）")

class BadcaseOutput(BaseModel):
    row_number: int
    error_type: str
    correct_intent_level: str = ""
    reason: str = ""
    created_time: str = ""
    updated_time: str = ""
    phone: str = ""
    lead_id: str = ""
    original_intent_level: str = ""
    ai_intent_level: str = ""

class BadcaseStatsOutput(BaseModel):
    total: int
    by_type: dict[str, int]
