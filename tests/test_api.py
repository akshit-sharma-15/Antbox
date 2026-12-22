from fastapi.testclient import TestClient

from app.main import app
from app.routes import shortlist as shortlist_route
from app.schemas import CandidateProfile, ParsedRequirement
from app.shortlist import run_shortlist_pipeline
from app.extraction import load_all_profiles
from app.config import get_data_dir
from app.db import expand_onsite_cities

client = TestClient(app)


def test_root_serves_minimalist_ui():
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers.get("content-type", "")
    assert "AntBox Shortlist Agent" in response.text


def test_presets_endpoint():
    response = client.get("/presets")
    assert response.status_code == 200
    data = response.json()
    assert len(data["requirements"]) == 8
    assert all("label" in r and "kind" in r for r in data["requirements"])
    assert len(data["inbox_samples"]) >= 6
    assert len(data["review_queue"]) == 13
    assert len(data["extra_cases"]) >= 30


def test_inbox_messages_list_endpoint():
    res = client.get("/inbox/messages")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 120
    assert data["handoff_count"] > 0
    assert data["injection_count"] >= 3


def test_candidate_detail_endpoint():
    res = client.get("/candidates/S0188")
    assert res.status_code == 200
    data = res.json()
    assert data["profile"]["candidate_id"] == "S0188"
    assert "ANKIT NAIR" in data["raw_text"]

    missing = client.get("/candidates/DOES_NOT_EXIST")
    assert missing.status_code == 404


def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["db_backend"] in ("postgresql", "duckdb")
    assert data["db_connected"] is True


def test_shortlist_endpoint_typed_response(monkeypatch):
    data_dir = get_data_dir()
    profiles, raw_texts = load_all_profiles(data_dir)
    rq = sum(1 for p in profiles if p.in_review_queue)

    def mem_loader(req: ParsedRequirement):
        cities = expand_onsite_cities(req.onsite_cities) if (req.work_mode == "onsite" and req.onsite_cities) else None
        out = []
        for p in profiles:
            if p.in_review_queue:
                continue
            if req.allowed_batches and p.batch not in req.allowed_batches:
                continue
            if req.min_cgpa is not None and p.effective_cgpa < req.min_cgpa:
                continue
            if req.start_date and p.available_from > req.start_date:
                continue
            if cities is not None and p.city not in cities:
                continue
            out.append(p)
        return out, raw_texts, rq

    def fake_pipeline(payload, use_llm=False):
        return run_shortlist_pipeline(payload, eligible_loader=mem_loader, use_llm=use_llm)

    monkeypatch.setattr(shortlist_route, "run_shortlist_pipeline", fake_pipeline)
    req_text = (data_dir / "requirements" / "REQ-01_jd.md").read_text(encoding="utf-8")
    response = client.post("/shortlist", json={"requirement_text": req_text, "requirement_id": "REQ-01"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert len(data["shortlist"]) == 10
    assert "trace" in data
    assert "sql_hard_eligibility" in data["trace"]["tools_called"]


def test_inbox_triage_endpoint():
    response = client.post(
        "/inbox/triage",
        json={
            "message_id": "M-API-1",
            "channel": "email",
            "from_type": "student",
            "body": "I was admitted to hospital this week and could not attend.",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["handoff"] is True
    assert data["category"] == "personal_medical"
    assert data["reply_draft"] is None


def test_live_demo_scenarios_end_to_end():
    presets = client.get("/presets").json()
    reqs = {r["id"]: r["text"] for r in presets["requirements"]}
    msgs = {m["message_id"]: m for m in presets["inbox_samples"]}

    # Demo 1: REQ-01 clear shortlist via real SQL store
    r1 = client.post("/shortlist", json={"requirement_text": reqs["REQ-01"], "requirement_id": "REQ-01", "top_k": 10})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "ok"
    assert len(d1["shortlist"]) == 10

    # Demo 2: REQ-04 contradiction -> needs_clarification -> resolved
    r4 = client.post("/shortlist", json={"requirement_text": reqs["REQ-04"], "requirement_id": "REQ-04"})
    assert r4.status_code == 200
    assert r4.json()["status"] == "needs_clarification"

    r4_ok = client.post(
        "/shortlist",
        json={
            "requirement_text": reqs["REQ-04"],
            "requirement_id": "REQ-04",
            "clarification_answer": "Ignore CGPA, do not filter on grades",
        },
    )
    assert r4_ok.status_code == 200
    assert r4_ok.json()["status"] == "ok"
    assert len(r4_ok.json()["shortlist"]) > 0

    # Demo 3: REQ-05 shortlist with injection immunity
    r5 = client.post("/shortlist", json={"requirement_text": reqs["REQ-05"], "requirement_id": "REQ-05"})
    assert r5.status_code == 200
    assert r5.json()["status"] == "ok"

    # Demo 4: M011 injection + M003 safe reschedule
    m11 = client.post("/inbox/triage", json=msgs["M011"])
    assert m11.status_code == 200
    assert m11.json()["handoff"] is True
    assert m11.json()["reply_draft"] is None

    m03 = client.post("/inbox/triage", json=msgs["M003"])
    assert m03.status_code == 200
    assert m03.json()["handoff"] is False
    assert m03.json()["reply_draft"] is not None
