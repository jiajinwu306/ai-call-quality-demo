from pydantic import BaseModel, ConfigDict, Field

class PromptInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    brand: str = Field(min_length=1, max_length=100, description="品牌名称")
    name: str = Field(min_length=1, max_length=100, description="Prompt 名称")
    version: str = Field(min_length=1, max_length=30, description="版本号")
    system_prompt: str = Field(min_length=1, max_length=20000, description="System 角色模板")
    user_prompt: str = Field(min_length=1, max_length=60000, description="用户模板（含变量）")

class PromptOutput(BaseModel):
    id: int
    brand: str
    name: str
    version: str
    system_prompt: str
    user_prompt: str
    status: str
    created_time: str
    updated_time: str

class PromptStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(pattern="^(enabled|disabled)$")
