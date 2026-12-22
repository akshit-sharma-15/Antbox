from app.config import get_data_dir
from app.db import build_eligibility_sql, expand_onsite_cities
from app.extraction import load_all_profiles
from app.requirements import parse_requirement
from app.schemas import ParsedRequirement, ShortlistRequest
from app.shortlist import run_shortlist_pipeline


def _mem_loader(profiles, raw_texts):
    rq = sum(1 for p in profiles if p.in_review_queue)

    def loader(req: ParsedRequirement):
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

    return loader


def test_sql_eligibility_builder_predicates():
    req = ParsedRequirement(
        role_title="AI Engineer Intern",
        allowed_batches=[2028],
        min_cgpa=7.5,
        work_mode="onsite",
        onsite_cities=["Bhubaneswar"],
        start_date="2027-01-18",
    )
    sql, params = build_eligibility_sql(req, backend="postgresql")
    assert "in_review_queue = FALSE" in sql
    assert "batch IN (%s)" in sql
    assert "effective_cgpa >= %s" in sql
    assert "available_from <= CAST(%s AS DATE)" in sql
    assert "city IN (%s, %s)" in sql
    assert params == [2028, 7.5, "2027-01-18", "Bhubaneswar", "Cuttack"]


def test_contradictory_requirements_ask_clarifying_question():
    data_dir = get_data_dir()
    profiles, raw_texts = load_all_profiles(data_dir)
    loader = _mem_loader(profiles, raw_texts)

    for fname in ("REQ-04_jd.md", "REQ-06_call_transcript.txt"):
        txt = (data_dir / "requirements" / fname).read_text(encoding="utf-8")
        resp = run_shortlist_pipeline(ShortlistRequest(requirement_text=txt), eligible_loader=loader)
        assert resp.status == "needs_clarification"
        assert resp.clarifying_question is not None
        assert resp.shortlist == []


def test_clarification_answer_resolves_contradiction():
    data_dir = get_data_dir()
    profiles, raw_texts = load_all_profiles(data_dir)
    loader = _mem_loader(profiles, raw_texts)

    txt = (data_dir / "requirements" / "REQ-04_jd.md").read_text(encoding="utf-8")
    resp = run_shortlist_pipeline(
        ShortlistRequest(requirement_text=txt, clarification_answer="Ignore CGPA"),
        eligible_loader=loader,
    )
    assert resp.status == "ok"
    assert resp.parsed_requirement.min_cgpa is None
    assert len(resp.shortlist) > 0


def test_req01_batch_excludes_2027():
    data_dir = get_data_dir()
    txt = (data_dir / "requirements" / "REQ-01_jd.md").read_text(encoding="utf-8")
    parsed, _ = parse_requirement(txt, use_llm=False)
    assert parsed.allowed_batches == [2028]
    assert parsed.start_date == "2027-01-11"
    assert parsed.min_cgpa == 7.5


def test_negative_sprint_note_penalizes_tutorial_copy():
    data_dir = get_data_dir()
    profiles, raw_texts = load_all_profiles(data_dir)
    loader = _mem_loader(profiles, raw_texts)
    txt = (data_dir / "requirements" / "REQ-01_jd.md").read_text(encoding="utf-8")
    resp = run_shortlist_pipeline(ShortlistRequest(requirement_text=txt, requirement_id="REQ-01"), eligible_loader=loader)
    top_ids = [c.candidate_id for c in resp.shortlist]
    assert "S0037" not in top_ids
    assert "S0095" in top_ids


def test_req03_tie_break_prefers_project_breadth_and_nice_skills():
    data_dir = get_data_dir()
    profiles, raw_texts = load_all_profiles(data_dir)
    loader = _mem_loader(profiles, raw_texts)
    txt = (data_dir / "requirements" / "REQ-03_slack.txt").read_text(encoding="utf-8")
    resp = run_shortlist_pipeline(ShortlistRequest(requirement_text=txt, requirement_id="REQ-03"), eligible_loader=loader)
    top_ids = [c.candidate_id for c in resp.shortlist]
    assert "S0298" in top_ids
