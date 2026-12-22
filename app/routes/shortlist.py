import os
from fastapi import APIRouter, HTTPException

from app.schemas import ShortlistRequest, ShortlistResponse
from app.shortlist import run_shortlist_pipeline

router = APIRouter(tags=["shortlist"])


@router.post("/shortlist", response_model=ShortlistResponse)
def create_shortlist(payload: ShortlistRequest) -> ShortlistResponse:
    if not payload.requirement_text.strip():
        raise HTTPException(status_code=400, detail="requirement_text cannot be empty")
    use_llm = os.getenv("ENABLE_LLM_RANKING", "false").lower() == "true"
    try:
        return run_shortlist_pipeline(payload, use_llm=use_llm)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Shortlist pipeline failed: {exc}") from exc
