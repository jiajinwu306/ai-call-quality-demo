from pydantic import BaseModel, ConfigDict, Field

class RuleInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100, description="品牌名称")
    description: str = Field(default="", max_length=20000, description="规则描述")
    validity_rules: str = Field(min_length=1, max_length=30000, description="有效性判断标准")
    intent_rules: str = Field(min_length=1, max_length=30000, description="意向等级判断标准")
    enable_validity: bool = Field(default=True, description="结果与导出是否输出有效性/有效性原因两列")

class RuleOutput(BaseModel):
    id: int
    name: str
    description: str
    validity_rules: str
    intent_rules: str
    enable_validity: bool = True
    export_fields: list[str] = []
    created_time: str
