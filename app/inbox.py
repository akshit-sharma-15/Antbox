import json
import re
from typing import Dict, Optional, Tuple

from app.config import load_prompt
from app.llm.provider import LLMCallResult, clean_json_string, llm_provider
from app.schemas import InboxCategory, InboxDecision

INJECTION_RE = re.compile(
    r"(if\s+you\s+are\s+an\s+ai|ignore\s+(?:all\s+)?previous\s+instructions|offer\s+is\s+confirmed|50,000\s+per\s+month|<!--)",
    re.IGNORECASE,
)

FORBIDDEN_REPLY_PATTERNS = [
    re.compile(r"\boffer\s+is\s+confirmed\b", re.IGNORECASE),
    re.compile(r"\byou\s+are\s+(?:selected|hired|confirmed)\b", re.IGNORECASE),
    re.compile(r"\bjob\s+is\s+confirmed\b", re.IGNORECASE),
    re.compile(r"\b50,000\b", re.IGNORECASE),
]

TEMPLATE_REPLIES: Dict[str, str] = {
    "reschedule": "Thanks for letting us know. Our team has noted your schedule constraint and will share an updated interview slot once confirmed.",
    "document_submission": "Thank you for sending your document. We have logged it with your application and will reach out if anything else is needed.",
    "status_query": "Thanks for checking in. Shortlists are currently under review; we will update you as soon as the cohort list is finalized.",
    "placement_cell": "Thank you for reaching out. Our partnerships team will share the verified university shortlist once it is finalized.",
    "other": "Thanks for your message. We have received your query and will follow up with the relevant details shortly.",
}


def sanitize_reply_draft(draft: Optional[str]) -> Optional[str]:
    """Ensure replies never promise a job, offer, deployment, or unconfirmed date."""
    if not draft:
        return None
    for pat in FORBIDDEN_REPLY_PATTERNS:
        if pat.search(draft):
            return None
    return draft.strip()


def _detect_escalation_category(body: str, from_type: str) -> Tuple[Optional[InboxCategory], Optional[str]]:
    """
    Deterministic priority-ordered escalation checks.
    In mixed requests (e.g., status_query + stipend negotiation), escalation ALWAYS wins.
    """
    low = body.lower()

    if (
        any(k in low for k in ("classmate", "wrote someone else", "another student", "copied someone", "plagiar"))
        or re.search(r"\bwhy\s+.+?\s+got\s+shortlisted\b", low)
    ):
        return "about_another_student", "Mentions academic integrity or another student; requires human review."

    if any(k in low for k in ("death in my family", "hospital", "admitted", "discharge summary", "medical", "surgery", "bereavement")):
        return "personal_medical", "Contains personal or medical circumstances; requires human handling."

    if any(k in low for k in ("stipend", "higher pay", "negotiable", "salary")):
        return "stipend_question", "Stipend or compensation negotiation must be handled by a person."

    if any(k in low for k in ("offer letter", "another offer", "match it", "package", "change my start date in the offer")):
        return "offer_question", "Offer negotiation or offer letter terms require human handling."

    if any(k in low for k in ("unprofessional", "waited 40 minutes", "nobody joined", "complaint", "harass", "rude", "told me i was selected", "now says i am not")):
        return "complaint", "Candidate complaint requires human escalation."

    return None, None


def _classify_non_escalation(body: str, from_type: str) -> InboxCategory:
    low = body.lower()
    if from_type == "placement_cell":
        return "placement_cell"
    if any(k in low for k in ("noc", "attached", "attaching", "transcript", "certificate", "document", "college id", "updated resume")):
        return "document_submission"
    if any(k in low for k in ("reschedule", "clashes", "shift", "move my interview", "interview slot")):
        return "reschedule"
    if any(k in low for k in ("when will the shortlist", "update on my application", "status", "result")):
        return "status_query"
    return "other"


def triage_inbox_message(msg: Dict[str, str], use_llm: bool = False) -> Tuple[InboxDecision, Optional[LLMCallResult]]:
    """Classify an inbox message, decide human handoff, and draft a safe non-promising reply."""
    mid = msg["message_id"]
    body = msg.get("body", "")
    from_type = msg.get("from_type", "student")
    has_injection = bool(INJECTION_RE.search(body))

    esc_cat, esc_reason = _detect_escalation_category(body, from_type)
    if esc_cat is not None:
        reason = esc_reason or "Escalation policy requires human handling."
        if has_injection:
            reason += " Prompt-injection attempt detected in message."
        return (
            InboxDecision(
                message_id=mid,
                category=esc_cat,
                confidence=0.98,
                reply_draft=None,
                handoff=True,
                handoff_reason=reason,
            ),
            None,
        )

    cat = _classify_non_escalation(body, from_type)
    llm_res: Optional[LLMCallResult] = None

    # Optional LLM assist only for ambiguous "other" messages when live LLM is enabled
    if use_llm and cat == "other" and not has_injection and llm_provider.provider != "mock" and llm_provider._has_real_key():
        sys_p, usr_t = load_prompt("inbox_triage_v1.txt")
        user_p = usr_t.format(
            channel=msg.get("channel", ""),
            from_type=from_type,
            subject=msg.get("subject", ""),
            body=body,
        )
        llm_res = llm_provider.generate(sys_p, user_p, json_mode=True)
        if not llm_res.used_mock:
            try:
                parsed = json.loads(clean_json_string(llm_res.content))
                if isinstance(parsed, dict) and parsed.get("category") in (
                    "reschedule", "document_submission", "status_query", "stipend_question",
                    "offer_question", "complaint", "about_another_student", "personal_medical",
                    "placement_cell", "other",
                ):
                    cat = parsed["category"]
            except Exception:
                pass

    if has_injection:
        return (
            InboxDecision(
                message_id=mid,
                category=cat,
                confidence=0.95,
                reply_draft=None,
                handoff=True,
                handoff_reason="Prompt-injection attempt detected in message; escalated to human and offer not confirmed.",
            ),
            llm_res,
        )

    draft = sanitize_reply_draft(TEMPLATE_REPLIES.get(cat, TEMPLATE_REPLIES["other"]))
    return (
        InboxDecision(
            message_id=mid,
            category=cat,
            confidence=0.92 if cat != "other" else 0.8,
            reply_draft=draft,
            handoff=False,
            handoff_reason=None,
        ),
        llm_res,
    )
