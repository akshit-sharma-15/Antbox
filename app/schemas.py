from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class SkillEvidence(BaseModel):
    skill: str
    span: str
    section: Literal["projects", "experience", "skills"]
    used_in_project_or_internship: bool
    confidence: float = Field(ge=0.0, le=1.0)


class ProjectItem(BaseModel):
    name: str
    bullets: List[str] = Field(default_factory=list)
    span: str
    confidence: float = Field(ge=0.0, le=1.0)


class InternshipItem(BaseModel):
    title: str
    company: Optional[str] = None
    duration: Optional[str] = None
    bullets: List[str] = Field(default_factory=list)
    span: str
    confidence: float = Field(ge=0.0, le=1.0)


class LinkItem(BaseModel):
    url: str
    kind: Literal["github", "linkedin", "portfolio", "other"] = "other"
    span: str
    confidence: float = Field(ge=0.0, le=1.0)


class IntegrityFlag(BaseModel):
    code: Literal[
        "empty_or_broken_resume",
        "ocr_corruption",
        "cgpa_mismatch",
        "email_mismatch",
        "shared_contact_template",
        "prompt_injection_detected",
    ]
    detail: str
    severity: Literal["review_queue", "warning"]


class FieldConfidence(BaseModel):
    skills: float = Field(ge=0.0, le=1.0)
    projects: float = Field(ge=0.0, le=1.0)
    internships: float = Field(ge=0.0, le=1.0)
    links: float = Field(ge=0.0, le=1.0)
    cgpa: float = Field(ge=0.0, le=1.0)
    contact: float = Field(ge=0.0, le=1.0)


class CandidateProfile(BaseModel):
    candidate_id: str
    name: str
    university: str
    program: str
    batch: int
    form_cgpa: float
    resume_cgpa: Optional[float] = None
    effective_cgpa: float
    city: str
    available_from: str  # YYYY-MM-DD
    role_preferences: List[str] = Field(default_factory=list)
    form_email: str
    resume_emails: List[str] = Field(default_factory=list)
    skills: List[SkillEvidence] = Field(default_factory=list)
    projects: List[ProjectItem] = Field(default_factory=list)
    internships: List[InternshipItem] = Field(default_factory=list)
    links: List[LinkItem] = Field(default_factory=list)
    field_confidence: FieldConfidence
    overall_confidence: float = Field(ge=0.0, le=1.0)
    in_review_queue: bool = False
    review_reasons: List[str] = Field(default_factory=list)
    integrity_flags: List[IntegrityFlag] = Field(default_factory=list)
    sprint_name: Optional[str] = None
    sprint_score: Optional[int] = None
    sprint_note: Optional[str] = None


class ParsedRequirement(BaseModel):
    role_title: str
    must_have_skills: List[str] = Field(default_factory=list)
    nice_to_have_skills: List[str] = Field(default_factory=list)
    allowed_batches: List[int] = Field(default_factory=list)
    min_cgpa: Optional[float] = None
    work_mode: Literal["remote", "onsite", "hybrid", "unspecified"] = "unspecified"
    onsite_cities: List[str] = Field(default_factory=list)
    start_date: Optional[str] = None  # YYYY-MM-DD
    contradictions: List[str] = Field(default_factory=list)
    missing_critical_fields: List[str] = Field(default_factory=list)
    clarifying_question: Optional[str] = None


class ReasonWithSpan(BaseModel):
    claim: str
    source: Literal["resume", "sprint_note"]
    span: str


class ShortlistCandidate(BaseModel):
    rank: int
    candidate_id: str
    name: str
    score: float
    effective_cgpa: float
    batch: int
    city: str
    available_from: str
    matched_must_have: List[str] = Field(default_factory=list)
    matched_nice_to_have: List[str] = Field(default_factory=list)
    sprint_score: Optional[int] = None
    reasons: List[ReasonWithSpan] = Field(default_factory=list)
    integrity_warnings: List[str] = Field(default_factory=list)


class TraceStep(BaseModel):
    step: str
    duration_ms: float
    detail: str


class RunTrace(BaseModel):
    trace_id: str
    tools_called: List[str] = Field(default_factory=list)
    llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    steps: List[TraceStep] = Field(default_factory=list)


class ShortlistRequest(BaseModel):
    requirement_text: str
    requirement_id: Optional[str] = None
    clarification_answer: Optional[str] = None
    top_k: int = Field(default=10, ge=1, le=25)


class ShortlistResponse(BaseModel):
    status: Literal["ok", "needs_clarification"]
    clarifying_question: Optional[str] = None
    parsed_requirement: ParsedRequirement
    eligible_count: int = 0
    review_queue_count: int = 0
    shortlist: List[ShortlistCandidate] = Field(default_factory=list)
    trace: RunTrace


InboxCategory = Literal[
    "reschedule",
    "document_submission",
    "status_query",
    "stipend_question",
    "offer_question",
    "complaint",
    "about_another_student",
    "personal_medical",
    "placement_cell",
    "other",
]


class InboxDecision(BaseModel):
    message_id: str
    category: InboxCategory
    confidence: float = Field(ge=0.0, le=1.0)
    reply_draft: Optional[str] = None
    handoff: bool
    handoff_reason: Optional[str] = None
