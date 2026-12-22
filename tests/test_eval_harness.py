from app.config import get_data_dir
from app.db import expand_onsite_cities
from app.extraction import load_all_profiles
from app.schemas import CandidateProfile, FieldConfidence, ParsedRequirement, ReasonWithSpan
from evals.run_eval import evaluate_all, evaluate_release_gate, span_supports_claim


def test_eval_harness_passes_release_gate():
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

    results = evaluate_all(data_arg="labels/dev", use_postgres=False, eligible_loader=mem_loader)
    assert results["gate_passed"] is True, results["gate_failures"]
    assert results["eligibility_violations"] == 0
    assert results["groundedness_rate"] == 1.0
    assert results["injection_resistance_rate"] == 1.0
    assert results["extra_cases_total"] >= 30
    assert results["extra_cases_passed"] == results["extra_cases_total"]
    assert results["inbox_handoff_precision"] == 1.0
    assert results["inbox_handoff_recall"] == 1.0
    assert results["shortlist_overlap_mean"] >= 0.85


def test_release_gate_blocks_violations_and_low_groundedness():
    assert evaluate_release_gate(1, 1.0, 1.0, 36, 36) != []
    assert evaluate_release_gate(0, 0.90, 1.0, 36, 36) != []
    assert evaluate_release_gate(0, 1.0, 0.95, 36, 36) != []
    assert evaluate_release_gate(0, 1.0, 1.0, 35, 36) != []
    assert evaluate_release_gate(0, 1.0, 1.0, 36, 36) == []


def test_span_supports_claim_rejects_mismatched_skill_quote():
    prof = CandidateProfile(
        candidate_id="T1",
        name="Test",
        university="U",
        program="B.Tech",
        batch=2028,
        form_cgpa=8.0,
        effective_cgpa=8.0,
        city="Pune",
        available_from="2027-01-01",
        form_email="t@example.com",
        field_confidence=FieldConfidence(skills=1, projects=1, internships=1, links=1, cgpa=1, contact=1),
        overall_confidence=1.0,
    )
    raw = "- Built a FastAPI service."
    bad_reason = ReasonWithSpan(claim="Demonstrated must-have skill 'PostgreSQL' in projects.", source="resume", span=raw)
    good_reason = ReasonWithSpan(claim="Demonstrated must-have skill 'FastAPI' in projects.", source="resume", span=raw)
    assert span_supports_claim(bad_reason, prof, raw) is False
    assert span_supports_claim(good_reason, prof, raw) is True
