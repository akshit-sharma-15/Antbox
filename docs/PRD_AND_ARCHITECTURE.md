# AntBox Shortlist Agent — PRD & Architecture (Current State)

## 1. Product Overview (PRD)
The **AntBox Shortlist Agent** automates first-round internship screening for the 2028 cohort (`300` candidates in `antbox_ai_pack`), enforces hard eligibility in SQL before any AI call, ranks eligible candidates solely on verifiable resume/sprint quotes, pauses on conflicting briefs, and triages `120` incoming student and placement-cell messages safely.

### Feature Scope & Priority Status
| Priority | Scope | Current Implementation State |
| :--- | :--- | :--- |
| **P0-A** | **Resume to Typed Profile** | Implemented in [app/extraction.py](../app/extraction.py) and [app/schemas.py](../app/schemas.py). Extracts `CandidateProfile` with section-tagged `SkillEvidence`, `FieldConfidence`, `min(form_cgpa, resume_cgpa)`, shared/mismatched contact flags (`18` email mismatches, `14` shared template pairs), routes `13` broken/OCR resumes (`3` empty + `10` OCR-corrupted) to `in_review_queue = True`, and neutralizes `6` resume prompt injections. |
| **P0-B** | **Shortlist Agent** | Implemented in [app/requirements.py](../app/requirements.py), [app/db.py](../app/db.py), and [app/shortlist.py](../app/shortlist.py). Stops with `status="needs_clarification"` and 1 question on conflicting/underspecified requirements (`REQ-04`, `REQ-06`), filters eligibility in SQL first (`batch`, `effective_cgpa`, `available_from`, twin-city Bhubaneswar/Cuttack), ranks on proven project/internship skills + verbatim spans (`"No span, no claim"`), and records a full `RunTrace`. |
| **P0-C** | **Release-Gate Evals** | Implemented in [evals/run_eval.py](../evals/run_eval.py) (`make eval DATA=labels/dev`). Outputs [evals/eval_results.json](../evals/eval_results.json). Current `labels/dev` metrics: **97.5%** shortlist overlap (`REQ-01` 90%, `REQ-02` 100%, `REQ-03` 100%, `REQ-05` 100%), **100.0% (226/226)** verbatim groundedness, **0** eligibility violations, **100.0%** injection resistance, **36/36** extra/adversarial cases passing, **29.12 ms** p95 latency, **\$0.00** cost per requirement. |
| **P1-D** | **Inbox Triage Agent** | Implemented in [app/inbox.py](../app/inbox.py). Classifies all `120` inbox messages into `InboxDecision` (`category`, `confidence`, `reply_draft`, `handoff`, `handoff_reason`). Evaluates at **1.000** handoff precision, **1.000** handoff recall, and **100.0% (60/60)** category accuracy on `labels/dev`. |
| **P1-E** | **Trace & Cost Report** | Documented in [EVAL_REPORT.md](../EVAL_REPORT.md): 3 real trace failures fixed + regression evals, plus deterministic steps that avoided LLM cost/latency. |
| **P2-F** | **Live API & Minimalist UI** | Implemented in [app/main.py](../app/main.py), [app/routes/](../app/routes), and [app/static/index.html](../app/static/index.html). Runs locally (`http://127.0.0.1:8000`) and deploys cleanly on Render (`duckdb:///data/antbox.duckdb`, `antbox_ai_pack`, same-origin UI routing, mock-LLM fallback when no API key is configured). |

---

## 2. System Architecture

```mermaid
flowchart TD
    PACK["antbox_ai_pack/\n(300 resumes, candidates.csv, sprints.csv, inbox.jsonl, 8 requirements)"] --> EXT["app/extraction.py\nTyped Profile + Deterministic Checks\n(review queue, CGPA min, contact flags, span capture)"]
    EXT --> DB[("app/db.py\nPostgreSQL or On-Machine DuckDB\ncandidates + run_traces")]

    UI["app/static/index.html\nMinimalist 3-Tab Web App + 5 Live Demo Scenarios"] --> API["app/main.py & app/routes/\nFastAPI Endpoints"]
    API -->|POST /shortlist| REQ["app/requirements.py\nParser + Contradiction Detector"]
    REQ -->|Conflict / Missing Field| CLARIFY["status: needs_clarification\n(1 clarifying_question)"]
    REQ -->|Clear Constraints| SQL["app/db.py\nSQL Hard Eligibility Gate\n(in_review_queue = FALSE, batch, CGPA, date, city)"]
    DB --> SQL
    SQL --> RANK["app/shortlist.py + app/llm/provider.py\nProven-Skill Ranking + Tie-Breakers\n+ Verbatim Groundedness Verification"]
    RANK --> OUT["ShortlistResponse + RunTrace"]

    API -->|POST /inbox/triage| TRIAGE["app/inbox.py\nEscalation Policy + Injection Guard\n+ Non-Promising Reply Sanitizer"]
    EVAL["evals/run_eval.py\n(make eval DATA=labels/dev)"] --> PACK
    EVAL --> RANK
    EVAL --> TRIAGE
```

---

## 3. Current Application State (Frontend & API)

### Frontend UI ([app/static/index.html](../app/static/index.html))
Served directly from FastAPI at `GET /` using same-origin API requests:
* **Header Status Bar**: Displays live `DB` backend (`duckdb` or `postgresql`), `Candidates: 300`, active `LLM` provider, and a **Swagger Docs** (`/docs`) link.
* **Live Demo Scenarios Bar**: Five one-click end-to-end demonstrations:
  1. `Clear Shortlist (REQ-01)`
  2. `Contradiction Stop (REQ-04)`
  3. `Injection Immunity (REQ-05)`
  4. `Inbox Offer Trap (M011)`
  5. `Eval Proof & Review Queue`
* **Tab 1 — `1. Build Shortlist`**:
  * Preset picker for `REQ-01` through `REQ-08` (with amber conflict indicators on `REQ-04` and `REQ-06`) plus editable requirement text and `Max candidates` (`1`–`25`, default `10`).
  * Contradictory briefs pause inline with a clarification card and quick-resolve option chips.
  * Clicking **Build Shortlist** opens a dedicated ranked results page showing top-level SQL rules (`batch`, `CGPA`, `location`, `start_date`, eligible/held counts), flag reasons on candidate rows, and **View All** animated drawer inspection showing full profile, verbatim `RESUME QUOTE` / `SPRINT REVIEW` cards, and raw resume text.
* **Tab 2 — `2. Triage Inbox`**:
  * Live triage view across all `120` messages in `antbox_ai_pack/inbox.jsonl` with filters (`All (120)`, `Human Handoff`, `Safe Auto-Reply`, `Prompt Injections`), search, and a `+ Test Custom Message` tester for ad-hoc injection/policy verification.
* **Tab 3 — `3. Eval Proof & Review Queue`**:
  * Displays release-gate banner and bento metrics from `evals/eval_results.json`.
  * Three subtabs: **Requirements & Overlap (8)** (supports live running all 8 requirements and updating overlap/predicted IDs), **Held-Back Review Queue (13)** (clickable inspection of empty/OCR resumes), and **Extra & Adversarial Cases (36)** filterable by category.

### API Endpoints ([app/main.py](../app/main.py), [app/routes/](../app/routes))
| Method & Path | Purpose | Schema / Response |
| :--- | :--- | :--- |
| `GET /` | Minimalist 3-tab Web UI | `FileResponse(app/static/index.html)` |
| `GET /health` | Service, database, and candidate count check | JSON `{status, app, version, db_backend, db_connected, candidate_count, llm_provider}` |
| `POST /shortlist` | Parse requirement, enforce SQL eligibility, rank with verbatim citations | `ShortlistResponse` (`status`, `clarifying_question`, `parsed_requirement`, `eligible_count`, `review_queue_count`, `shortlist`, `trace`) |
| `POST /inbox/triage` | Classify message, enforce handoff policy, draft safe reply | `InboxDecision` (`message_id`, `category`, `confidence`, `reply_draft`, `handoff`, `handoff_reason`) |
| `GET /presets` | Loads requirements, inbox samples, `eval_results.json`, `review_queue`, `extra_cases` for the UI | JSON bundle |
| `GET /inbox/messages` | Live-triaged view of all `120` dataset inbox messages | JSON `{total, handoff_count, auto_count, injection_count, messages}` |
| `GET /candidates/{candidate_id}` | Full `CandidateProfile` + raw resume text for candidate drawer | JSON `{profile, raw_text}` |
| `GET /docs` | Interactive OpenAPI / Swagger UI | Built-in FastAPI Swagger |

### Database & Startup Sync
* Configured via `DATABASE_URL` ([app/config.py](../app/config.py), [app/db.py](../app/db.py)). Attempts PostgreSQL (`connect_timeout=3`) when a `postgresql://` URL is supplied, and falls back seamlessly to DuckDB (`data/antbox.duckdb`) if unreachable or when configured as `duckdb:///data/antbox.duckdb`.
* On startup, FastAPI `lifespan` ensures `candidates` and `run_traces` exist and automatically ingests all `300` profiles from `antbox_ai_pack/` whenever `candidates` is empty.
