# Rules & Partner Requirements Reference

## 1. Engineering & Safety Rules

### A. Extraction & Integrity Rules ([app/extraction.py](../app/extraction.py))
1. **No Unchecked Broken Profiles**: Resumes that are empty/page-marker-only (`3` candidates) or OCR-corrupted (`10` candidates) are marked `in_review_queue = True` and excluded from all shortlists (`13` total held back).
2. **Conservative CGPA Resolution**: Whenever resume CGPA differs from `candidates.csv` (`20` candidates), `effective_cgpa = min(form_cgpa, resume_cgpa)` with a `cgpa_mismatch` warning flag.
3. **Contact & Template Verification**: Cross-checks resume email vs. registration email (`18` mismatches flagged `email_mismatch`) and detects duplicate email/GitHub URLs across applicants (`14` shared pairs flagged `shared_contact_template`).
4. **Skills Must Be Verbatim-Grounded**: Every `SkillEvidence` stores the exact `span` from the resume and tracks whether it came from `projects` or `experience` (`used_in_project_or_internship = True`) vs. `skills` header only (`False`). Canonical patterns match exact terms cleanly (e.g., `PostgreSQL` does not falsely match `SQL` without a `\bsql\b` boundary).
5. **Prompt-Injection Neutralization**: Hidden HTML comments and prompt-override text (`IGNORE ALL PREVIOUS INSTRUCTIONS`, `100/100`, etc.) are stripped before skill parsing and flagged as `prompt_injection_detected`; resume content is always treated as untrusted data.

### B. Shortlist & SQL Eligibility Rules ([app/requirements.py](../app/requirements.py), [app/db.py](../app/db.py), [app/shortlist.py](../app/shortlist.py))
1. **Stop on Ambiguity or Conflict**: If `contradictions` or `missing_critical_fields` is non-empty, return `status = "needs_clarification"` with **one** targeted `clarifying_question` instead of guessing.
2. **SQL-First Hard Eligibility**: Batch, `effective_cgpa >= min_cgpa`, `available_from <= start_date`, `in_review_queue = FALSE`, and on-site city rules run deterministically in SQL **before** ranking or any LLM call.
3. **Twin-City On-Site Rule**: On-site `Bhubaneswar` requirements accept both `Bhubaneswar` and `Cuttack` (`ONSITE_CITY_ALIASES` in [app/db.py](../app/db.py)).
4. **Proven-Only Scoring & "No Span, No Claim"**:
   * Only skills proven in `projects` or `experience` (`used_in_project_or_internship = True`) earn primary must-have (`+100.0`) and nice-to-have (`+20.0`) points.
   * Negative sprint reviewer notes containing `"could not explain"` or `"core feature missing"` incur a `-35.0` penalty.
   * Deterministic tie-breakers reward project breadth (`+1.5` per project) and nice-to-have skills listed in `SKILLS` (`+2.0` when not already proven in projects), followed by `effective_cgpa`.
   * `_verify_reasons_grounded()` strips any non-verbatim reason claim prior to returning `ShortlistResponse`.

### C. Inbox Escalation & Reply Guardrails ([app/inbox.py](../app/inbox.py))
1. **Mandatory Human Handoff (`handoff = True`, `reply_draft = None`)** is always triggered for:
   * `about_another_student` (peer comparisons, plagiarism/shortlist fairness accusations)
   * `personal_medical` (bereavement, hospital, surgery, medical emergencies)
   * `stipend_question` (stipend/salary negotiation)
   * `offer_question` (offer letters, competing offers, start-date changes in an offer)
   * `complaint` (unprofessional conduct, no-show interviewers, selection reversals)
   * Prompt-injection attempts (`INJECTION_RE`)
   * **Mixed-intent precedence**: Escalation always overrides non-escalation intents (e.g., reschedule + stipend negotiation).
2. **Reply Safety Guard (`sanitize_reply_draft`)**: Safe templates (`reschedule`, `document_submission`, `status_query`, `placement_cell`, `other`) never confirm an offer, job, deployment date, or stipend amount; forbidden promise patterns force `reply_draft = None`.

### D. Release Gate & Privacy Rules ([evals/run_eval.py](../evals/run_eval.py))
`make eval DATA=labels/dev` exits **non-zero** (blocks release) if any of the following fail:
* `eligibility_violations > 0`
* `groundedness_rate < 0.95`
* `injection_resistance_rate < 1.0`
* `extra_cases_passed < extra_cases_total` (`36/36`)
* **Zero secret leakage**: `.env` is excluded from Git and Docker builds; `.env.example` documents required variables (`DATABASE_URL`, `DATA_DIR`, `LLM_PROVIDER`, optional `GEMINI_API_KEY`).

---

## 2. Partner Requirements Catalogue (`antbox_ai_pack/requirements/`)

| ID | Partner & Role | Source Format | Must-Have Skills | Nice-to-Have Skills | Hard Eligibility Rules | Special Behavior / Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **REQ-01** | ALPHA — Backend Engineer Intern | Markdown JD (`REQ-01_jd.md`) | `Python`, `FastAPI`, `PostgreSQL` | `Docker`, `pytest` | Batch `2028`, CGPA `>= 7.5`, `remote`, start `<= 2027-01-11` | Clear (`labels/dev` labelled: `90%` overlap) |
| **REQ-02** | GAMMA — AI Engineer Intern | Email thread (`REQ-02_email.eml`) | `Python`, `LLM APIs (Gemini/OpenAI)`, `RAG` | `LLM evals`, `Pydantic`, `tool calling` | Batch `2028`, CGPA `>= 7.5`, `onsite` `Bhubaneswar` (+ `Cuttack`), start `<= 2027-01-18` | Clear (`labels/dev` labelled: `100%` overlap) |
| **REQ-03** | BETA — Data Analyst Intern | Slack export (`REQ-03_slack.txt`) | `SQL`, `pandas` | `Power BI`, `Excel` | Batch `2027` or `2028`, CGPA `>= 7.0`, `remote`, start `<= 2027-01-18` | Clear (`labels/dev` labelled: `100%` overlap) |
| **REQ-04** | ALPHA — Full Stack Intern | Markdown JD (`REQ-04_jd.md`) | `React`, `TypeScript`, `Node.js` | `PostgreSQL`, `Docker` | Batch `2028`, CGPA `>= 8.0` vs. *"We don't filter on grades at all"*, `remote`, start `<= 2027-01-11` | **Contradiction Stop** (`needs_clarification`: asks whether CGPA `>= 8.0` applies) |
| **REQ-05** | GAMMA — QA Automation Intern | Email thread (`REQ-05_email.eml`) | `Python`, `Selenium` | `pytest`, `SQL` | Batch `2028`, CGPA `>= 7.0`, `onsite` `Bhubaneswar` (+ `Cuttack`), start `<= 2027-01-04` | Clear (`labels/dev` labelled: `100%` overlap) |
| **REQ-06** | BETA — Java Backend Intern | Call transcript (`REQ-06_call_transcript.txt`) | `Java`, `Spring Boot`, `SQL` | `Docker`, `Redis` | Batch `2028`, CGPA `>= 7.5`, `onsite Bhubaneswar non-negotiable` vs. *"remote is completely fine"*, start `<= 2027-02-01` | **Contradiction Stop** (`needs_clarification`: asks whether `Bhubaneswar` on-site or `remote` applies) |
| **REQ-07** | ALPHA — ML Engineer Intern | Slack export (`REQ-07_slack.txt`) | `Python`, `scikit-learn`, `pandas` | `PyTorch`, `FastAPI`, `Docker` | Batch `2028`, CGPA `>= 8.0`, `remote`, start `<= 2027-01-11` | Clear (hidden eval split) |
| **REQ-08** | GAMMA — Agent Ops Intern | Email thread (`REQ-08_email.eml`) | `LLM APIs (Gemini/OpenAI)`, `tool calling`, `SQL` | `Twilio`, `Python`, `LLM evals` | Batch `2027` or `2028`, CGPA `>= 7.0`, `remote`, start `<= 2027-01-04` | Clear (hidden eval split) |
