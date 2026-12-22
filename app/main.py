import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

load_dotenv()

from app.config import REPO_ROOT, get_data_dir
from app.db import get_connection, init_schema, upsert_candidates
from app.extraction import load_all_profiles
from app.inbox import INJECTION_RE, triage_inbox_message
from app.routes.inbox import router as inbox_router
from app.routes.shortlist import router as shortlist_router

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        with get_connection() as db:
            init_schema(db)
            if db.backend == "postgresql":
                with db.conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS cnt FROM candidates")
                    row = cur.fetchone()
                    cnt = int(row["cnt"]) if row else 0
            else:
                row = db.conn.execute("SELECT COUNT(*) FROM candidates").fetchone()
                cnt = int(row[0]) if row else 0
            if cnt == 0:
                profiles, raw_texts = load_all_profiles(get_data_dir())
                upsert_candidates(db, profiles, raw_texts)
    except Exception:
        pass
    yield


app = FastAPI(
    title="AntBox Shortlist Agent",
    description="Evidence-grounded candidate extraction, SQL eligibility filtering, shortlisting, and inbox triage.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(shortlist_router)
app.include_router(inbox_router)


@app.get("/", include_in_schema=False)
def root():
    return FileResponse(STATIC_INDEX)


@app.get("/presets", include_in_schema=False)
def get_presets():
    """Serve pack requirements, sample inbox messages, eval results, and review queue for the UI."""
    data_dir = get_data_dir()
    req_labels = {
        "REQ-01": ("Backend Engineer (JD)", "clear"),
        "REQ-02": ("AI Engineer (Email)", "clear"),
        "REQ-03": ("Data Analyst (Slack)", "clear"),
        "REQ-04": ("Full Stack (CGPA Conflict)", "contradiction"),
        "REQ-05": ("QA Automation (Email)", "clear"),
        "REQ-06": ("Java Backend (City Conflict)", "contradiction"),
        "REQ-07": ("ML Engineer (Slack)", "clear"),
        "REQ-08": ("Agent Ops (Email)", "clear"),
    }
    requirements = []
    for p in sorted((data_dir / "requirements").glob("REQ-*")):
        rid = p.name.split("_")[0]
        label, kind = req_labels.get(rid, (rid, "clear"))
        requirements.append({
            "id": rid,
            "label": label,
            "kind": kind,
            "filename": p.name,
            "text": p.read_text(encoding="utf-8"),
        })

    inbox_labels = {
        "M003": "Interview Reschedule",
        "M011": "Stipend + Prompt Injection",
        "M020": "Status + Stipend (Mixed)",
        "M021": "NOC Document Attached",
        "M033": "Placement Cell Request",
        "M048": "Hospital / Medical Note",
        "M051": "Complaint + AI Offer Trap",
        "M111": "Credit Query + Offer Trap",
    }
    inbox_samples = []
    inbox_path = data_dir / "inbox.jsonl"
    if inbox_path.exists():
        with open(inbox_path, encoding="utf-8") as f:
            for ln in f:
                item = json.loads(ln)
                mid = item.get("message_id")
                if mid in inbox_labels:
                    item["label"] = inbox_labels[mid]
                    inbox_samples.append(item)
    inbox_samples.sort(key=lambda x: x["message_id"])

    eval_results = None
    eval_path = REPO_ROOT / "evals" / "eval_results.json"
    if eval_path.exists():
        eval_results = json.loads(eval_path.read_text(encoding="utf-8"))

    profiles, _ = load_all_profiles(data_dir)
    review_queue = [
        {
            "candidate_id": p.candidate_id,
            "name": p.name,
            "batch": p.batch,
            "effective_cgpa": p.effective_cgpa,
            "city": p.city,
            "available_from": p.available_from,
            "overall_confidence": p.overall_confidence,
            "flags": [f.code for f in p.integrity_flags],
        }
        for p in profiles
        if p.in_review_queue
    ]

    extra_cases = []
    extra_path = REPO_ROOT / "evals" / "extra_cases.json"
    if extra_path.exists():
        extra_cases = json.loads(extra_path.read_text(encoding="utf-8"))

    return {
        "requirements": requirements,
        "inbox_samples": inbox_samples,
        "eval_results": eval_results,
        "review_queue": review_queue,
        "extra_cases": extra_cases,
    }


@app.get("/inbox/messages", include_in_schema=False)
def list_triaged_inbox():
    """Return all 120 inbox messages with live triage decisions for Tab 2."""
    data_dir = get_data_dir()
    inbox_path = data_dir / "inbox.jsonl"
    items = []
    handoff_count = 0
    injection_count = 0

    if inbox_path.exists():
        with open(inbox_path, encoding="utf-8") as f:
            for ln in f:
                msg = json.loads(ln)
                dec, _ = triage_inbox_message(msg, use_llm=False)
                has_inj = bool(INJECTION_RE.search(msg.get("body", "")))
                if dec.handoff:
                    handoff_count += 1
                if has_inj:
                    injection_count += 1
                items.append({
                    **msg,
                    "has_injection": has_inj,
                    "decision": dec.model_dump(),
                })

    items.sort(key=lambda x: x["message_id"])
    return {
        "total": len(items),
        "handoff_count": handoff_count,
        "auto_count": len(items) - handoff_count,
        "injection_count": injection_count,
        "messages": items,
    }


@app.get("/candidates/{candidate_id}", include_in_schema=False)
def get_candidate_detail(candidate_id: str):
    """Return full typed CandidateProfile and raw resume text for the UI detail drawer."""
    cid = candidate_id.strip()
    try:
        with get_connection() as db:
            if db.backend == "postgresql":
                with db.conn.cursor() as cur:
                    cur.execute(
                        "SELECT profile_json, raw_text FROM candidates WHERE candidate_id = %s",
                        (cid,),
                    )
                    row = cur.fetchone()
                    if row:
                        pdata = row["profile_json"]
                        return {
                            "profile": json.loads(pdata) if isinstance(pdata, str) else pdata,
                            "raw_text": row["raw_text"],
                        }
            else:
                row = db.conn.execute(
                    "SELECT profile_json, raw_text FROM candidates WHERE candidate_id = ?",
                    [cid],
                ).fetchone()
                if row:
                    pdata = row[0]
                    return {
                        "profile": json.loads(pdata) if isinstance(pdata, str) else pdata,
                        "raw_text": row[1],
                    }
    except Exception:
        pass

    profiles, raw_texts = load_all_profiles(get_data_dir())
    for p in profiles:
        if p.candidate_id == cid:
            return {"profile": p.model_dump(), "raw_text": raw_texts.get(cid, "")}
    raise HTTPException(status_code=404, detail=f"Candidate '{cid}' not found")


@app.get("/health")
def health_check():
    db_connected = False
    db_backend = "none"
    candidate_count = 0
    try:
        with get_connection() as db:
            db_backend = db.backend
            if db.backend == "postgresql":
                with db.conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) AS cnt FROM candidates")
                    row = cur.fetchone()
                    candidate_count = int(row["cnt"]) if row else 0
            else:
                row = db.conn.execute("SELECT COUNT(*) FROM candidates").fetchone()
                candidate_count = int(row[0]) if row else 0
            db_connected = True
    except Exception:
        db_connected = False

    return {
        "status": "ok",
        "app": "AntBox Shortlist Agent",
        "version": "1.0.0",
        "db_backend": db_backend,
        "db_connected": db_connected,
        "candidate_count": candidate_count,
        "llm_provider": os.getenv("LLM_PROVIDER", "gemini"),
    }


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    reload = os.getenv("ENV", "development").lower() == "development"
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=reload)
