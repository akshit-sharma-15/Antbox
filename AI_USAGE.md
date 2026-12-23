# AI Usage

## 1. Tools I Used
- **AI Playground** — Used first to discuss the problem, plan the architecture, and write the initial docs (`docs/PRD_AND_ARCHITECTURE.md`, `docs/RULES_AND_REQUIREMENTS.md`, `ASSUMPTIONS.md`).
- **Antigravity (Hydrogen model)** — Used inside the workspace to build the project step by step (following `prompts/`), write tests and evals, and fix bugs.

## 2. What AI Helped Build (Prompts Folder)
- **Setup & Core Pipeline (`01`–`05`)**
  - Project layout, Pydantic schemas, and FastAPI setup (`app/schemas.py`, `app/main.py`)
  - Resume extraction, review queue, CGPA checks, and contact flags (`app/extraction.py`, `app/ingest.py`)
  - Requirement parser, contradiction stop, and SQL filtering (`app/requirements.py`, `app/db.py`)
  - Quote-backed shortlist ranking and LLM wrapper (`app/shortlist.py`, `app/llm/provider.py`)
  - Inbox triage, human handoff rules, and reply guardrails (`app/inbox.py`)
- **Evals & Tests (`06`)**
  - Release-gate script (`evals/run_eval.py`), 36 extra/adversarial cases (`evals/extra_cases.json`), and 27 pytest tests (`tests/`)
- **Bug Fixes & UI (`07`–`11`)**
  - Trace bug fixes, ranking overlap fixes (`07`, `09`)
  - Minimalist 3-tab Web UI, separate shortlist page, animated detail view, and redesigned Inbox/Eval pages (`08`, `10`, `11`)
- **Runtime LLM Prompts**
  - Versioned prompt templates (`extract_profile_v1.txt`, `parse_requirement_v1.txt`, `rank_shortlist_v1.txt`, `inbox_triage_v1.txt`)

## 3. Where the Tool Was Wrong & How I Caught It

1. **Email dates and start dates leaked into eligibility rules**
   - *Wrong:* The parser picked `2027` from `"Available to start by 11 January 2027"` into `REQ-01` batch eligibility, and picked `"Date: Mon, 7 Dec 2026"` from email headers as the start date on `REQ-02` and `REQ-05` (dropping eligible candidates to `0`).
   - *How I caught it:* Running `make eval DATA=labels/dev` showed `0` eligible students on email briefs and `2027` students sneaking into `REQ-01`.
   - *Fix:* Stripped email headers and start-date text before parsing batch years, and only checked lines mentioning start/join dates.

2. **Shortlist overlap bugs (`PostgreSQL` vs `SQL`, Aditya `S0037`, and `REQ-03`)**
   - *Wrong:* Resumes with `"PostgreSQL"` falsely matched `"SQL"`, Aditya (`S0037`) stayed in `REQ-01` despite a sprint note saying he copied from a tutorial and could not explain parts of it, and `REQ-03` ranked `S0160` over `S0298` purely by CGPA even though `S0298` had more projects and listed nice-to-have skills.
   - *How I caught it:* I compared the generated shortlists against `labels/dev/shortlists.csv` and checked the mismatched resumes directly.
   - *Fix:* Matched `SQL` strictly with `\bsql\b`, penalized negative `"could not explain"` sprint notes, and added tie-breakers for project count and listed nice-to-have skills (bringing overlap to `97.5%`).

3. **Missing inbox escalations and UI update bugs (`REQ-06`–`REQ-08` & layout)**
   - *Wrong:* Some complaints (*"told me I was selected and now says I am not"*) and peer comparisons (*"why someone else got shortlisted"*) were not handed off to a human. In the UI, shortlisted students sat under the input form, flag reasons were hidden at the bottom, and clicking `REQ-06`–`REQ-08` did not update the Eval Proof table.
   - *How I caught it:* Checked inbox outputs against `labels/dev/inbox_labels.csv` and tested every preset and tab live in the browser.
   - *Fix:* Added the missing escalation rules (`1.000` handoff precision/recall), moved shortlisted students to their own clean page with top-level flag reasons and animated drawers, and made all 8 requirements update live in the Eval tab.
