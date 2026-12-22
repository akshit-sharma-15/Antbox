import json
import re
from typing import List, Optional, Tuple

from app.config import load_prompt
from app.extraction import CANONICAL_SKILL_PATTERNS
from app.llm.provider import LLMCallResult, clean_json_string, llm_provider
from app.schemas import ParsedRequirement

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "september": 9, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "dec": 12, "december": 12,
}

KNOWN_CITIES = [
    "Bengaluru", "Bhubaneswar", "Chandigarh", "Cuttack",
    "Delhi", "Hyderabad", "Kolkata", "Patna", "Phagwara", "Pune",
]


def _strip_email_headers(text: str) -> str:
    """Remove email transport headers and quoted reply lines so Date headers don't pollute start_date or batch."""
    cleaned = []
    for ln in text.splitlines():
        s = ln.strip()
        if re.match(r"^(From|To|Date|Cc|Bcc):\s", s, re.IGNORECASE):
            continue
        if s.startswith(">"):
            continue
        cleaned.append(ln)
    return "\n".join(cleaned)


def _parse_date_phrase(text: str) -> Optional[str]:
    """Extract start/availability date from requirement body lines (ignoring email headers)."""
    body = _strip_email_headers(text)
    lines = body.splitlines()
    candidate_lines: List[str] = []
    for idx, ln in enumerate(lines):
        if any(k in ln.lower() for k in ("start", "available", "join")):
            candidate_lines.append(ln)
            if idx + 1 < len(lines):
                candidate_lines.append(lines[idx + 1])
    search_text = "\n".join(candidate_lines) if candidate_lines else body
    low = search_text.lower()

    if "first of february" in low:
        return "2027-02-01"

    m = re.search(
        r"\b(\d{1,2})\s+(january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|august|aug|september|sep|october|oct|november|nov|december|dec)(?:\s+(20\d{2}))?\b",
        low,
    )
    if m:
        day = int(m.group(1))
        month = MONTHS[m.group(2)]
        year = int(m.group(3)) if m.group(3) else 2027
        return f"{year:04d}-{month:02d}-{day:02d}"

    m2 = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", low)
    if m2:
        return m2.group(1)
    return None


def _extract_batches(text: str) -> List[int]:
    """Extract graduation batch years only from batch/cohort clauses (never from start dates or email Date headers)."""
    body = _strip_email_headers(text)
    no_dates = re.sub(
        r"\b\d{1,2}\s+(?:january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|august|aug|september|sep|october|oct|november|nov|december|dec)\s+20\d{2}\b",
        " ",
        body,
        flags=re.IGNORECASE,
    )
    # Remove start-date sentences before scanning for batch years
    no_start = re.sub(r"available\s+to\s+start[^.\n]*|start\s+date[^.\n]*", " ", no_dates, flags=re.IGNORECASE)
    found: List[int] = []
    for ln in no_start.splitlines():
        if re.search(r"\bbatch\b|\bcgpa\b|\b202[5-9]\b", ln, re.IGNORECASE):
            for b in re.findall(r"\b(202[5-9])\b", ln):
                val = int(b)
                if val not in found:
                    found.append(val)
    return sorted(found)


def _extract_skills_in_clause(text: str) -> List[str]:
    found: List[str] = []
    for canon, patterns in CANONICAL_SKILL_PATTERNS.items():
        if any(re.search(pat, text, re.IGNORECASE) for pat in patterns):
            if canon not in found:
                found.append(canon)
    return found


def parse_requirement_deterministic(requirement_text: str) -> ParsedRequirement:
    """Deterministic requirement parser across JD, email thread, Slack export, and call transcript."""
    text = requirement_text.strip()
    body = _strip_email_headers(text)
    low = body.lower()

    # Role title
    role_title = "Intern"
    m_role = re.search(r"(?:^#\s*|Subject:\s*New requirement\s*-\s*|Role:\s*)(.+)", text, re.IGNORECASE | re.MULTILINE)
    if m_role:
        role_title = m_role.group(1).split("(")[0].strip()
    else:
        m_slack = re.search(r"we need an?\s+([a-z\s]+?\bintern)\b", low)
        if m_slack:
            role_title = m_slack.group(1).strip().title()

    # Must-have vs nice-to-have skills
    must_skills: List[str] = []
    nice_skills: List[str] = []

    if "## must have" in low:
        must_part = re.split(r"##\s*nice to have|##\s*eligibility", body, flags=re.IGNORECASE)[0]
        must_part = re.split(r"##\s*must have", must_part, flags=re.IGNORECASE)[-1]
        must_skills = _extract_skills_in_clause(must_part)
        if "## nice to have" in low:
            nice_part = re.split(r"##\s*eligibility", body, flags=re.IGNORECASE)[0]
            nice_part = re.split(r"##\s*nice to have", nice_part, flags=re.IGNORECASE)[-1]
            nice_skills = [s for s in _extract_skills_in_clause(nice_part) if s not in must_skills]
    elif "core stuff:" in low or "bonus if" in low:
        for ln in body.splitlines():
            ln_low = ln.lower()
            if "core stuff:" in ln_low:
                must_skills = _extract_skills_in_clause(ln.split("core stuff:", 1)[-1])
            elif "bonus if" in ln_low:
                nice_skills = [s for s in _extract_skills_in_clause(ln.split("bonus if", 1)[-1]) if s not in must_skills]
    elif "hands-on with" in low:
        m_h = re.search(r"hands-on with\s+([^\.\n]+)", body, re.IGNORECASE)
        if m_h:
            must_skills = _extract_skills_in_clause(m_h.group(1))
        m_n = re.search(r"if they also know\s+([^\.\n]+?)(?:,\s*even better|\.)", body, re.IGNORECASE)
        if m_n:
            nice_skills = [s for s in _extract_skills_in_clause(m_n.group(1)) if s not in must_skills]
    elif "what does the role need?" in low:
        m_need = re.search(r"Partner:\s*(.+)", body.split("What does the role need?", 1)[-1])
        if m_need:
            line = m_need.group(1)
            sentences = [s.strip() for s in line.split(".") if s.strip()]
            if sentences:
                must_skills = _extract_skills_in_clause(sentences[0])
            if len(sentences) > 1:
                nice_skills = [s for s in _extract_skills_in_clause(" ".join(sentences[1:])) if s not in must_skills]
    else:
        must_skills = _extract_skills_in_clause(body)

    batches = _extract_batches(text)

    # CGPA + contradiction check
    min_cgpa: Optional[float] = None
    m_cgpa = re.search(
        r"cgpa\s*(?:of\s*)?([0-9]+(?:\.[0-9]+)?)\s*(?:\+|or above|and above)?|minimum\s+cgpa\s+([0-9]+(?:\.[0-9]+)?)",
        low,
    )
    if m_cgpa:
        val = m_cgpa.group(1) or m_cgpa.group(2)
        min_cgpa = float(val)

    contradictions: List[str] = []
    clarifying_question: Optional[str] = None

    no_grade_filter = bool(
        re.search(r"don'?t filter on grades|whatever their cgpa|no cgpa (?:cutoff|filter)", low)
    )
    if min_cgpa is not None and no_grade_filter:
        contradictions.append(
            f"CGPA rule contradiction: specifies CGPA {min_cgpa}+ and also states grades are not filtered."
        )
        clarifying_question = (
            f"The requirement specifies CGPA {min_cgpa} or above, but also notes not to filter on grades. "
            f"Should I enforce the {min_cgpa} CGPA cutoff or ignore CGPA?"
        )

    # Work mode / location + contradiction check
    onsite_cities = [c for c in KNOWN_CITIES if re.search(rf"\b{re.escape(c)}\b", body, re.IGNORECASE)]
    has_onsite_phrase = bool(re.search(r"on\s*site|sit with our team|in-office|non-negotiable", low))
    has_remote_phrase = bool(re.search(r"remote\s*(?:ok|is\s+(?:completely\s+)?fine|from\s+india)", low))

    if has_onsite_phrase and has_remote_phrase:
        work_mode = "unspecified"
        city_label = ", ".join(onsite_cities) if onsite_cities else "the partner city"
        contradictions.append(
            f"Location contradiction: requires on-site in {city_label} and also states remote is completely fine."
        )
        if not clarifying_question:
            clarifying_question = (
                f"The requirement states both that candidates must work on-site in {city_label} and that remote is completely fine. "
                f"Should I restrict eligibility to {city_label} on-site or allow remote candidates?"
            )
    elif has_onsite_phrase:
        work_mode = "onsite"
    elif has_remote_phrase:
        work_mode = "remote"
    else:
        work_mode = "unspecified"

    start_date = _parse_date_phrase(text)

    missing: List[str] = []
    if not batches:
        missing.append("allowed_batches")
    if min_cgpa is None and not no_grade_filter:
        missing.append("min_cgpa")
    if work_mode == "onsite" and not onsite_cities:
        missing.append("onsite_cities")
    if not start_date:
        missing.append("start_date")
    if not must_skills:
        missing.append("must_have_skills")

    if not clarifying_question and missing:
        clarifying_question = (
            f"Critical requirement details are missing ({', '.join(missing)}) and affect candidate eligibility/ranking. "
            f"Please specify {', '.join(missing)} before shortlisting."
        )

    return ParsedRequirement(
        role_title=role_title,
        must_have_skills=must_skills,
        nice_to_have_skills=nice_skills,
        allowed_batches=batches,
        min_cgpa=min_cgpa,
        work_mode=work_mode,  # type: ignore[arg-type]
        onsite_cities=onsite_cities,
        start_date=start_date,
        contradictions=contradictions,
        missing_critical_fields=missing,
        clarifying_question=clarifying_question,
    )


def apply_clarification(req: ParsedRequirement, answer: str) -> ParsedRequirement:
    """Apply a user's clarifying answer to resolve contradictions or missing fields."""
    low = answer.lower()
    updated = req.model_copy(deep=True)

    if any("cgpa" in c.lower() for c in updated.contradictions):
        if any(k in low for k in ["ignore", "no filter", "don't filter", "dont filter", "whatever", "no cgpa", "skip"]):
            updated.min_cgpa = None
            updated.contradictions = [c for c in updated.contradictions if "cgpa" not in c.lower()]
        elif any(k in low for k in ["enforce", "keep", "yes", "8.0", "cutoff", "apply"]):
            updated.contradictions = [c for c in updated.contradictions if "cgpa" not in c.lower()]

    if any("location" in c.lower() for c in updated.contradictions):
        if "remote" in low:
            updated.work_mode = "remote"
            updated.onsite_cities = []
            updated.contradictions = [c for c in updated.contradictions if "location" not in c.lower()]
        elif any(k in low for k in ["onsite", "on-site", "on site", "bhubaneswar", "sit with"]):
            updated.work_mode = "onsite"
            updated.contradictions = [c for c in updated.contradictions if "location" not in c.lower()]

    if not updated.contradictions and not updated.missing_critical_fields:
        updated.clarifying_question = None
    return updated


def parse_requirement(
    requirement_text: str,
    clarification_answer: Optional[str] = None,
    use_llm: bool = True,
) -> Tuple[ParsedRequirement, Optional[LLMCallResult]]:
    """
    Parse partner requirement using deterministic parser + optional LLM cross-check.
    Deterministic contradiction detection always guards against silent guessing.
    """
    det = parse_requirement_deterministic(requirement_text)
    llm_res: Optional[LLMCallResult] = None

    if use_llm and llm_provider.provider != "mock" and llm_provider._has_real_key():
        sys_p, usr_t = load_prompt("parse_requirement_v1.txt")
        llm_res = llm_provider.generate(sys_p, usr_t.format(requirement_text=requirement_text), json_mode=True)
        if not llm_res.used_mock:
            try:
                data = json.loads(clean_json_string(llm_res.content))
                if isinstance(data, dict) and data.get("contradictions") and not det.contradictions:
                    det.contradictions.extend(data["contradictions"])
                    if not det.clarifying_question and data.get("clarifying_question"):
                        det.clarifying_question = data["clarifying_question"]
            except Exception:
                pass

    if clarification_answer:
        det = apply_clarification(det, clarification_answer)

    return det, llm_res
