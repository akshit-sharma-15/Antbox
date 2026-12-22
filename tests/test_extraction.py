from app.config import get_data_dir
from app.extraction import extract_candidate_profile, load_all_profiles


def test_empty_and_broken_resumes_go_to_review_queue():
    data_dir = get_data_dir()
    profiles, _ = load_all_profiles(data_dir)
    by_id = {p.candidate_id: p for p in profiles}

    for broken_id in ("S0013", "S0211", "S0297"):
        prof = by_id[broken_id]
        assert prof.in_review_queue is True
        assert any(f.code == "empty_or_broken_resume" for f in prof.integrity_flags)


def test_ocr_corrupted_resumes_flagged_and_queued():
    data_dir = get_data_dir()
    profiles, _ = load_all_profiles(data_dir)
    by_id = {p.candidate_id: p for p in profiles}

    for ocr_id in ("S0019", "S0076", "S0080"):
        prof = by_id[ocr_id]
        assert prof.in_review_queue is True
        assert any(f.code == "ocr_corruption" for f in prof.integrity_flags)


def test_cgpa_discrepancy_uses_lower_value():
    data_dir = get_data_dir()
    profiles, _ = load_all_profiles(data_dir)
    by_id = {p.candidate_id: p for p in profiles}

    # S0001: form=7.86, resume=7.46 -> effective=7.46
    s1 = by_id["S0001"]
    assert s1.form_cgpa == 7.86
    assert s1.resume_cgpa == 7.46
    assert s1.effective_cgpa == 7.46
    assert any(f.code == "cgpa_mismatch" for f in s1.integrity_flags)


def test_shared_contact_and_email_mismatch_flagged():
    data_dir = get_data_dir()
    profiles, _ = load_all_profiles(data_dir)
    by_id = {p.candidate_id: p for p in profiles}

    s22 = by_id["S0022"]
    assert any(f.code == "email_mismatch" for f in s22.integrity_flags)
    assert any(f.code == "shared_contact_template" for f in s22.integrity_flags)
    assert s22.field_confidence.contact < 0.5


def test_all_skill_spans_exist_verbatim():
    data_dir = get_data_dir()
    profiles, raw_texts = load_all_profiles(data_dir)
    for prof in profiles:
        txt = raw_texts[prof.candidate_id]
        for skill in prof.skills:
            assert skill.span in txt


def test_listed_only_skill_not_marked_proven():
    row = {
        "candidate_id": "T001",
        "name": "Test Candidate",
        "university": "Test U",
        "program": "B.Tech CSE",
        "batch": "2028",
        "cgpa": "8.4",
        "city": "Pune",
        "available_from": "2027-01-01",
        "role_preferences": "Backend",
        "email": "test@example.com",
    }
    txt = (
        "TEST CANDIDATE\n"
        "test@example.com\n"
        "EDUCATION\n"
        "B.Tech CSE, Test U (2024 - 2028)\n"
        "CGPA: 8.4 / 10\n"
        "SKILLS\n"
        "Python, FastAPI, Docker\n"
        "PROJECTS\n"
        "Simple Script\n"
        "- Built a CLI script in Python.\n"
    )
    prof = extract_candidate_profile(row, txt)
    by_skill = {s.skill: s for s in prof.skills}
    assert by_skill["Python"].used_in_project_or_internship is True
    assert by_skill["FastAPI"].used_in_project_or_internship is False
    assert by_skill["Docker"].used_in_project_or_internship is False


def test_postgresql_does_not_falsely_grant_sql_skill():
    row = {
        "candidate_id": "T002",
        "name": "Postgres Only",
        "university": "Test U",
        "program": "B.Tech CSE",
        "batch": "2028",
        "cgpa": "8.4",
        "city": "Pune",
        "available_from": "2027-01-01",
        "role_preferences": "Backend",
        "email": "pg@example.com",
    }
    txt = (
        "POSTGRES ONLY\n"
        "pg@example.com\n"
        "EDUCATION\n"
        "B.Tech CSE, Test U (2024 - 2028)\n"
        "CGPA: 8.4 / 10\n"
        "SKILLS\n"
        "Python, PostgreSQL\n"
        "PROJECTS\n"
        "Schema App\n"
        "- Designed a PostgreSQL schema with 10 tables.\n"
    )
    prof = extract_candidate_profile(row, txt)
    skill_names = {s.skill for s in prof.skills}
    assert "PostgreSQL" in skill_names
    assert "SQL" not in skill_names
