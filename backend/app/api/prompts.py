from fastapi import APIRouter, Response

from app.schemas.prompts import PromptInput, PromptOutput, PromptStatusInput
from app.services import prompt_service

router = APIRouter(prefix="/prompts", tags=["Prompt管理"])

@router.get("", response_model=list[PromptOutput])
def list_prompts():
    return prompt_service.list_prompts()

@router.get("/{prompt_id}", response_model=PromptOutput)
def get_prompt(prompt_id: int):
    return prompt_service.get_prompt(prompt_id)

@router.post("", response_model=PromptOutput, status_code=201)
def create_prompt(payload: PromptInput):
    return prompt_service.create_prompt(payload)

@router.put("/{prompt_id}", response_model=PromptOutput, status_code=201)
def save_new_version(prompt_id: int, payload: PromptInput):
    return prompt_service.save_new_version(prompt_id, payload)

@router.put("/{prompt_id}/status", response_model=PromptOutput)
def set_status(prompt_id: int, payload: PromptStatusInput):
    return prompt_service.set_status(prompt_id, payload.status)
