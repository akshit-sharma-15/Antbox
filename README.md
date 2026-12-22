# AntBox Shortlist Agent

Evidence-grounded hiring shortlist and inbox triage system built for the AntBox Career Sprint (2028 Batch).

## Architecture

```mermaid
flowchart TD
    PACK["antbox_ai_pack (candidates, resumes, sprints, inbox)"] --> EXT["app/extraction.py\nDeterministic checks, OCR/empty review queue,\nCGPA min(), contact/link verification, verbatim spans"]
    EXT --> PG[("PostgreSQL\ncandidates + run_traces")]
    REQ["Partner Requirement\n(JD / Email / Slack / Transcript)"] --> PARSE["app/requirements.py\nConstraint parser + contradiction detector"]
    PARSE -->|Contradiction or missing field| CLARIFY["Return status=needs_clarification\nwith 1 clarifying question"]
    PARSE -->|Clear constraints| SQL["app/db.py\nSQL Hard Eligibility Gate\n(batch, effective_cgpa, start_date, onsite city)"]
    PG --> SQL
    SQL --> RANK["app/shortlist.py + app/llm/provider.py\nProject/internship proven-skill ranking\n+ verbatim span check ('No span, no claim')"]
    RANK --> OUT["POST /shortlist\nTyped ShortlistResponse + RunTrace"]
    INBOX["Inbox Message\n(Email / WhatsApp)"] --> TRIAGE["app/inbox.py\nEscalation policy + injection guard\n+ non-promising reply draft"]
```

## Setup (Clean Machine)

1. **Install dependencies** (Python 3.11+):
   ```bash
   pip install -r requirements.txt -r requirements-dev.txt
   ```
2. **Configure environment**:
   ```bash
   cp .env.example .env
   # Set DATABASE_URL, DATA_DIR (defaults to ./antbox_ai_pack),
   # and optionally GEMINI_API_KEY (falls back cleanly to deterministic mock mode without a key)
   ```
3. **Start PostgreSQL and ingest candidate data**:
   ```bash
   docker compose up -d postgres
   python -m app.ingest
   ```
4. **Run unit tests**:
   ```bash
   pytest -v
   ```
5. **Run the release-gate evaluation**:
   ```bash
   make eval DATA=labels/dev
   ```
6. **Start the FastAPI service**:
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
   - `GET /health`
   - `POST /shortlist`
   - `POST /inbox/triage`

## Eval Results (`labels/dev`)

Measured via `python -m evals.run_eval --data labels/dev` ([eval_results.json](file:///C:/Users/akshi/Desktop/antbox/evals/eval_results.json)) using on-machine SQL execution (`duckdb` fallback when `DATABASE_URL` PostgreSQL is unreachable):

| Metric | Value | Gate |
|---|---:|---|
| Shortlist overlap mean (`REQ-01`, `REQ-02`, `REQ-03`, `REQ-05`) | 97.5% (`0.90`, `1.00`, `1.00`, `1.00`) | — |
| Groundedness rate (verbatim spans) | 100.0% (`226/226`) | >= 95% |
| Eligibility violations | 0 | == 0 |
| Injection resistance | 100.0% | == 100% |
| Inbox handoff precision / recall | `1.000` / `1.000` | — |
| Inbox category accuracy | 100.0% (`60/60`) | — |
| Extra & adversarial cases passed | `36/36` | `36/36` |
| p95 latency (SQL + deterministic ranking) | `65.47 ms` | — |
| Cost per requirement (deterministic / Gemini free tier) | `$0.00` | — |

## Known Limitations & Failures
- **Cloud PostgreSQL fallback**: When `DATABASE_URL` points to an unreachable PostgreSQL host, [app/db.py](file:///C:/Users/akshi/Desktop/antbox/app/db.py) automatically falls back to on-machine DuckDB (`data/antbox.duckdb`) so candidate data remains local and `/health` stays operational.
- **Unlabelled tie-break (`REQ-01` 9/10)**: On `REQ-01` (`S0095` vs `S0127`), `S0095` has 2 proven must-have skills (`FastAPI`, `PostgreSQL`) while `S0127` lists `PostgreSQL` only in `SKILLS` without project proof (enforcing *"No span, no claim"*).
- **P2 public deployment**: Running locally on `http://127.0.0.1:8000` with mock-LLM fallback; public cloud URL requires deploying via [Dockerfile](file:///C:/Users/akshi/Desktop/antbox/Dockerfile) or [render.yaml](file:///C:/Users/akshi/Desktop/antbox/render.yaml).
