from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.inbox import triage_inbox_message
from app.schemas import InboxDecision

router = APIRouter(tags=["inbox"])


class InboxTriageRequest(BaseModel):
    message_id: str = "ADHOC"
    channel: str = "email"
    from_type: str = "student"
    from_id: str = ""
    subject: Optional[str] = ""
    body: str


@router.post("/inbox/triage", response_model=InboxDecision)
def triage_message(payload: InboxTriageRequest) -> InboxDecision:
    if not payload.body.strip():
        raise HTTPException(status_code=400, detail="body cannot be empty")
    decision, _ = triage_inbox_message(payload.model_dump())
    return decision
