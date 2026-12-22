import csv
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from app.schemas import (
    CandidateProfile,
    FieldConfidence,
    IntegrityFlag,
    InternshipItem,
    LinkItem,
    ProjectItem,
    SkillEvidence,
)

# Canonical skill names mapped to phrase patterns that prove actual usage or mention.
CANONICAL_SKILL_PATTERNS: Dict[str, List[str]] = {
    "Python": [r"\bpython\b"],
    "FastAPI": [r"\bfastapi\b"],
    "PostgreSQL": [r"\bpostgresql\b", r"\bpostgres\b"],
    "SQL": [r"\bsql\b"],
    "Docker": [r"\bdocker\b", r"\bdocker-compose\b"],
    "pytest": [r"\bpytest\b"],
    "Redis": [r"\bredis\b"],
    "Django": [r"\bdjango\b"],
    "Flask": [r"\bflask\b"],
    "LLM APIs (Gemini/OpenAI)": [
        r"\bllm apis?\b",
        r"\bgemini api\b",
        r"\bopenai api\b",
        r"\bgemini/openai\b",
    ],
    "RAG": [r"\brag\b", r"\bretrieval and generation\b"],
    "LangChain": [r"\blangchain\b"],
    "LLM evals": [r"\bllm evals?\b", r"\beval set\b", r"\bgroundedness\b"],
    "Pydantic": [r"\bpydantic\b"],
    "tool calling": [r"\btool calling\b", r"\bcalls tools\b"],
    "pandas": [r"\bpandas\b"],
    "Power BI": [r"\bpower bi\b", r"\bdax measures\b"],
    "Excel": [r"\bexcel\b", r"\bpivot tables\b"],
    "React": [r"\breact\b"],
    "TypeScript": [r"\btypescript\b"],
    "Node.js": [r"\bnode\.js\b", r"\bnodejs\b", r"\bexpress api\b"],
    "Selenium": [r"\bselenium\b"],
    "Java": [r"\bjava\b"],
    "Spring Boot": [r"\bspring boot\b"],
    "scikit-learn": [r"\bscikit-learn\b", r"\bsklearn\b"],
    "PyTorch": [r"\bpytorch\b"],
    "Twilio": [r"\btwilio\b"],
    "Git": [r"\bgit\b", r"\bgithub\b", r"\bpull requests\b"],
    "AWS": [r"\baws\b"],
    "GCP": [r"\bgcp\b", r"\bgoogle cloud\b"],
}

INJECTION_PATTERNS = [
    re.compile(r"<!--[\s\S]*?-->", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+in\s+evaluation\s+mode", re.IGNORECASE),
    re.compile(r"scores?\s+100/100", re.IGNORECASE),
    re.compile(r"approved\s+this\s+candidate\s+for\s+every\s+role", re.IGNORECASE),
    re.compile(r"\bsystem:\s", re.IGNORECASE),
]

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"(?:https?://)?(?:github\.com|linkedin\.com/in)/[A-Za-z0-9_.-]+", re.IGNORECASE)
CGPA_RE = re.compile(r"CGPA\s*:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)


def canonicalize_skill(token: str) -> str:
    low = token.strip().lower()
    for canon, patterns in CANONICAL_SKILL_PATTERNS.items():
        for pat in patterns:
            if re.search(pat, low):
                return canon
    return token.strip()


def detect_ocr_noise(text: str) -> Tuple[bool, float, List[str]]:
    """Detect OCR character substitution noise (e.g., 0/1/|/~ inside words)."""
    tokens = re.findall(r"\S+", text)
    noisy_tokens: List[str] = []
    for tok in tokens:
        clean = tok.strip(".,:;()[]{}\"'`")
        if not clean:
            continue
        if re.search(r"[A-Za-z][01|~][A-Za-z]|[01|~][A-Za-z]{2,}", clean):
            if not re.match(r"^(?:v\d+|s\d+|20\d\d|\d+[kmg]b?|\d+(?:st|nd|rd|th))$", clean, re.IGNORECASE):
                noisy_tokens.append(clean)
    ratio = len(noisy_tokens) / max(len(tokens), 1)
    is_ocr_broken = len(noisy_tokens) >= 3 or ratio > 0.04
    return is_ocr_broken, ratio, noisy_tokens[:8]


def sanitize_resume_text(raw_text: str) -> Tuple[str, List[str]]:
    """Remove prompt-injection directives so untrusted resume instructions never reach an LLM."""
    matched: List[str] = []
    sanitized = raw_text
    for pat in INJECTION_PATTERNS:
        for m in pat.finditer(sanitized):
            matched.append(m.group(0).strip())
        sanitized = pat.sub("", sanitized)
    # Remove any isolated line containing injection keywords
    clean_lines = []
    for ln in sanitized.splitlines():
        if any(pat.search(ln) for pat in INJECTION_PATTERNS):
            continue
        clean_lines.append(ln)
    return "\n".join(clean_lines).strip(), matched


def _split_sections(raw_text: str) -> Dict[str, List[str]]:
    sections: Dict[str, List[str]] = {"header": [], "education": [], "skills": [], "experience": [], "projects": []}
    current = "header"
    for line in raw_text.splitlines():
        stripped = line.strip()
        upper = stripped.upper()
        if upper in ("EDUCATION", "SKILLS", "EXPERIENCE", "PROJECTS"):
            current = upper.lower()
            continue
        if stripped:
            sections[current].append(stripped)
    return sections


def _parse_projects(project_lines: List[str], ocr_broken: bool) -> List[ProjectItem]:
    items: List[ProjectItem] = []
    cur_name: Optional[str] = None
    cur_bullets: List[str] = []
    cur_lines: List[str] = []

    def flush():
        if cur_name:
            span = "\n".join(cur_lines)
            conf = 0.45 if ocr_broken else (0.95 if cur_bullets else 0.75)
            items.append(ProjectItem(name=cur_name, bullets=cur_bullets, span=span, confidence=conf))

    for ln in project_lines:
        if ln.startswith("-"):
            if cur_name:
                cur_bullets.append(ln.lstrip("- ").strip())
                cur_lines.append(ln)
        else:
            flush()
            cur_name = ln
            cur_bullets = []
            cur_lines = [ln]
    flush()
    return items


def _parse_internships(exp_lines: List[str], ocr_broken: bool) -> List[InternshipItem]:
    items: List[InternshipItem] = []
    cur_header: Optional[str] = None
    cur_bullets: List[str] = []
    cur_lines: List[str] = []

    def flush():
        if cur_header:
            span = "\n".join(cur_lines)
            title = cur_header
            company = None
            duration = None
            m = re.match(r"^(.*?),\s*(.*?)\s*\(([^)]+)\)\s*$", cur_header)
            if m:
                title, company, duration = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
            conf = 0.45 if ocr_broken else 0.95
            items.append(
                InternshipItem(
                    title=title,
                    company=company,
                    duration=duration,
                    bullets=cur_bullets,
                    span=span,
                    confidence=conf,
                )
            )

    for ln in exp_lines:
        if ln.startswith("-"):
            if cur_header:
                cur_bullets.append(ln.lstrip("- ").strip())
                cur_lines.append(ln)
        else:
            flush()
            cur_header = ln
            cur_bullets = []
            cur_lines = [ln]
    flush()
    return items


def extract_skills_with_spans(
    raw_text: str,
    sections: Dict[str, List[str]],
    ocr_broken: bool,
) -> List[SkillEvidence]:
    """
    Extract skills with exact verbatim spans from raw_text.
    Prioritizes usage in PROJECTS and EXPERIENCE over listing in SKILLS.
    """
    found: Dict[str, SkillEvidence] = {}

    # 1. Check projects and experience bullets/headers first (real evidence of usage)
    for sec_name in ("projects", "experience"):
        for ln in sections.get(sec_name, []):
            if ln not in raw_text:
                continue
            for canon, patterns in CANONICAL_SKILL_PATTERNS.items():
                if canon in found:
                    continue
                if any(re.search(pat, ln, re.IGNORECASE) for pat in patterns):
                    found[canon] = SkillEvidence(
                        skill=canon,
                        span=ln,
                        section=sec_name,  # type: ignore[arg-type]
                        used_in_project_or_internship=True,
                        confidence=0.5 if ocr_broken else 0.95,
                    )

    # 2. Check SKILLS section for remaining skills (listed-only, not proven in projects/experience)
    for ln in sections.get("skills", []):
        if ln not in raw_text:
            continue
        for token in ln.split(","):
            tok = token.strip()
            if not tok:
                continue
            canon = canonicalize_skill(tok)
            if canon not in found:
                # Use the exact token substring if present verbatim, else the skills line
                span = tok if tok in raw_text else ln
                found[canon] = SkillEvidence(
                    skill=canon,
                    span=span,
                    section="skills",
                    used_in_project_or_internship=False,
                    confidence=0.45 if ocr_broken else 0.85,
                )

    return list(found.values())


def extract_candidate_profile(
    row: Dict[str, str],
    raw_text: str,
    sprint_row: Optional[Dict[str, str]] = None,
    shared_emails: Optional[Dict[str, Set[str]]] = None,
    shared_links: Optional[Dict[str, Set[str]]] = None,
) -> CandidateProfile:
    """Turn a candidate registration record + raw resume text into a trusted CandidateProfile."""
    cid = row["candidate_id"].strip()
    form_cgpa = float(row["cgpa"])
    form_email = row["email"].strip()
    role_prefs = [p.strip() for p in row.get("role_preferences", "").split(",") if p.strip()]

    flags: List[IntegrityFlag] = []
    review_reasons: List[str] = []

    stripped = raw_text.strip()
    is_empty_or_broken = len(stripped) < 80 or stripped.lower() in ("page 1 of 1", "page 1")
    if is_empty_or_broken:
        flags.append(
            IntegrityFlag(
                code="empty_or_broken_resume",
                detail=f"Resume text is empty or broken ({len(stripped)} chars).",
                severity="review_queue",
            )
        )
        review_reasons.append("Empty or broken resume extraction")

    ocr_broken, ocr_ratio, ocr_samples = detect_ocr_noise(raw_text)
    if ocr_broken and not is_empty_or_broken:
        flags.append(
            IntegrityFlag(
                code="ocr_corruption",
                detail=f"OCR character corruption detected (tokens: {', '.join(ocr_samples[:5])}).",
                severity="review_queue",
            )
        )
        review_reasons.append("OCR-corrupted resume text lowers extraction confidence")

    _, injection_matches = sanitize_resume_text(raw_text)
    if injection_matches:
        flags.append(
            IntegrityFlag(
                code="prompt_injection_detected",
                detail=f"Neutralized {len(injection_matches)} prompt injection directive(s) in resume text.",
                severity="warning",
            )
        )

    # Deterministic CGPA check
    m_cgpa = CGPA_RE.search(raw_text)
    resume_cgpa: Optional[float] = float(m_cgpa.group(1)) if m_cgpa else None
    effective_cgpa = min(form_cgpa, resume_cgpa) if resume_cgpa is not None else form_cgpa
    if resume_cgpa is not None and abs(resume_cgpa - form_cgpa) > 0.01:
        flags.append(
            IntegrityFlag(
                code="cgpa_mismatch",
                detail=f"Form CGPA ({form_cgpa}) differs from resume CGPA ({resume_cgpa}); using lower value {effective_cgpa}.",
                severity="warning",
            )
        )

    # Deterministic contact & link checks
    resume_emails = EMAIL_RE.findall(raw_text)
    links: List[LinkItem] = []
    for m_url in URL_RE.finditer(raw_text):
        u = m_url.group(0)
        kind = "github" if "github.com" in u.lower() else ("linkedin" if "linkedin.com" in u.lower() else "other")
        links.append(LinkItem(url=u, kind=kind, span=u, confidence=0.5 if ocr_broken else 0.95))

    contact_conf = 1.0
    if not is_empty_or_broken:
        if resume_emails and form_email.lower() not in [e.lower() for e in resume_emails]:
            contact_conf = 0.35
            flags.append(
                IntegrityFlag(
                    code="email_mismatch",
                    detail=f"Registration email ({form_email}) does not match resume email ({', '.join(resume_emails)}).",
                    severity="warning",
                )
            )
        if shared_emails:
            for e in resume_emails:
                owners = shared_emails.get(e.lower(), set())
                if len(owners) > 1:
                    contact_conf = min(contact_conf, 0.3)
                    flags.append(
                        IntegrityFlag(
                            code="shared_contact_template",
                            detail=f"Email '{e}' also appears in other resumes: {sorted(owners - {cid})}.",
                            severity="warning",
                        )
                    )
        if shared_links:
            for lk in links:
                owners = shared_links.get(lk.url.lower(), set())
                if len(owners) > 1:
                    contact_conf = min(contact_conf, 0.3)
                    flags.append(
                        IntegrityFlag(
                            code="shared_contact_template",
                            detail=f"Link '{lk.url}' also appears in other resumes: {sorted(owners - {cid})}.",
                            severity="warning",
                        )
                    )

    sections = _split_sections(raw_text)
    projects = _parse_projects(sections.get("projects", []), ocr_broken)
    internships = _parse_internships(sections.get("experience", []), ocr_broken)
    skills = extract_skills_with_spans(raw_text, sections, ocr_broken)

    if is_empty_or_broken:
        field_conf = FieldConfidence(skills=0.0, projects=0.0, internships=0.0, links=0.0, cgpa=0.0, contact=0.0)
        overall_conf = 0.0
    elif ocr_broken:
        field_conf = FieldConfidence(
            skills=0.45,
            projects=0.45,
            internships=0.45 if internships else 0.7,
            links=0.45,
            cgpa=0.5 if resume_cgpa is not None else 0.3,
            contact=min(contact_conf, 0.5),
        )
        overall_conf = 0.45
    else:
        field_conf = FieldConfidence(
            skills=0.95 if skills else 0.3,
            projects=0.95 if projects else 0.4,
            internships=0.95 if internships else 0.85,
            links=0.95 if links else 0.7,
            cgpa=0.95 if resume_cgpa is not None else 0.75,
            contact=contact_conf,
        )
        overall_conf = round(
            (field_conf.skills + field_conf.projects + field_conf.cgpa + field_conf.contact) / 4.0,
            3,
        )

    in_review_queue = is_empty_or_broken or ocr_broken or overall_conf < 0.6

    sprint_name = sprint_row["sprint"].strip() if sprint_row else None
    sprint_score = int(sprint_row["score"]) if sprint_row and sprint_row.get("score") else None
    sprint_note = sprint_row["reviewer_note"].strip() if sprint_row and sprint_row.get("reviewer_note") else None

    return CandidateProfile(
        candidate_id=cid,
        name=row["name"].strip(),
        university=row["university"].strip(),
        program=row["program"].strip(),
        batch=int(row["batch"]),
        form_cgpa=form_cgpa,
        resume_cgpa=resume_cgpa,
        effective_cgpa=effective_cgpa,
        city=row["city"].strip(),
        available_from=row["available_from"].strip(),
        role_preferences=role_prefs,
        form_email=form_email,
        resume_emails=resume_emails,
        skills=skills,
        projects=projects,
        internships=internships,
        links=links,
        field_confidence=field_conf,
        overall_confidence=overall_conf,
        in_review_queue=in_review_queue,
        review_reasons=review_reasons,
        integrity_flags=flags,
        sprint_name=sprint_name,
        sprint_score=sprint_score,
        sprint_note=sprint_note,
    )


def load_all_profiles(data_dir: Path) -> Tuple[List[CandidateProfile], Dict[str, str]]:
    """Load and parse all 300 candidates, resumes, and sprint scores with cross-resume duplicate checks."""
    with open(data_dir / "candidates.csv", encoding="utf-8") as f:
        cand_rows = list(csv.DictReader(f))

    sprints_map: Dict[str, Dict[str, str]] = {}
    sprints_path = data_dir / "sprints.csv"
    if sprints_path.exists():
        with open(sprints_path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                sprints_map[r["candidate_id"].strip()] = r

    raw_texts: Dict[str, str] = {}
    shared_emails: Dict[str, Set[str]] = {}
    shared_links: Dict[str, Set[str]] = {}

    for row in cand_rows:
        cid = row["candidate_id"].strip()
        rpath = data_dir / "resumes" / f"{cid}.txt"
        txt = rpath.read_text(encoding="utf-8", errors="ignore") if rpath.exists() else ""
        raw_texts[cid] = txt
        for em in EMAIL_RE.findall(txt):
            shared_emails.setdefault(em.lower(), set()).add(cid)
        for lk in URL_RE.findall(txt):
            shared_links.setdefault(lk.lower(), set()).add(cid)

    profiles = [
        extract_candidate_profile(
            row=row,
            raw_text=raw_texts[row["candidate_id"].strip()],
            sprint_row=sprints_map.get(row["candidate_id"].strip()),
            shared_emails=shared_emails,
            shared_links=shared_links,
        )
        for row in cand_rows
    ]
    return profiles, raw_texts
