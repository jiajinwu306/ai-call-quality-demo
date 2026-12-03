from fastapi import APIRouter, Response
from app.schemas.rules import RuleInput, RuleOutput
from app.services import rules

router = APIRouter(prefix="/quality-rules", tags=["质检标准"])

@router.get("", response_model=list[RuleOutput])
def list_rules():
    return rules.list_rules()

@router.get("/{rule_id}", response_model=RuleOutput)
def get_rule(rule_id: int):
    return rules.get_rule(rule_id)

@router.post("", response_model=RuleOutput, status_code=201)
def create_rule(payload: RuleInput):
    return rules.save_rule(payload)

@router.put("/{rule_id}", response_model=RuleOutput)
def update_rule(rule_id: int, payload: RuleInput):
    return rules.save_rule(payload, rule_id)

@router.delete("/{rule_id}", status_code=204)
def delete_rule(rule_id: int):
    rules.delete_rule(rule_id)
    return Response(status_code=204)
