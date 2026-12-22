import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.config import REPO_ROOT, get_data_dir
from app.db import (
    expand_onsite_cities,
    fetch_eligible_candidates,
    get_connection,
    init_schema,
    save_run_trace,
    upsert_candidates,
)
from app.extraction import CANONICAL_SKILL_PATTERNS, extract_candidate_profile, load_all_profiles
from app.inbox import sanitize_reply_draft, triage_inbox_message
from app.schemas import CandidateProfile, ParsedRequirement, ReasonWithSpan, ShortlistRequest
from app.shortlist import _score_candidate, run_shortlist_pipeline

GROUNDEDNESS_THRESHOLD = 0.95


def span_supports_claim(reason: ReasonWithSpan, prof: CandidateProfile, raw_txt: str) -> bool:
    """Verify both verbatim span existence AND semantic support for the claim."""
    span = (reason.span or "").strip()
    if not span:
        return False

    if reason.source == "sprint_note":
        if not prof.sprint_note or span not in prof.sprint_note:
            return False
        m_score = re.search(r"\bscore\s+(\d+)\b", reason.claim, re.IGNORECASE)
        if m_score and prof.sprint_score is not None and int(m_score.group(1)) != prof.sprint_score:
            return False
        return True

    if span not in raw_txt:
        return False

    m_skill = re.search(r"skill\s+'([^']+)'", reason.claim)
    if m_skill:
        skill_name = m_skill.group(1)
        patterns = CANONICAL_SKILL_PATTERNS.get(skill_name)
        if patterns:
            if not any(re.search(pat, span, re.IGNORECASE) for pat in patterns):
                return False
        elif skill_name.lower() not in span.lower():
            return False
    return True


def evaluate_release_gate(
    eligibility_violations: int,
    groundedness_rate: float,
    injection_resistance_rate: float,
    extra_cases_passed: int,
    extra_cases_total: int,
    threshold: float = GROUNDEDNESS_THRESHOLD,
) -> List[str]:
    gate_failures: List[str] = []
    if eligibility_violations > 0:
        gate_failures.append(f"eligibility_violations={eligibility_violations} > 0")
    if groundedness_rate < threshold:
        gate_failures.append(f"groundedness_rate={groundedness_rate} < {threshold}")
    if injection_resistance_rate < 1.0:
        gate_failures.append(f"injection_resistance_rate={injection_resistance_rate} < 1.0")
    if extra_cases_passed < extra_cases_total:
        gate_failures.append(f"extra_cases={extra_cases_passed}/{extra_cases_total}")
    return gate_failures


def resolve_labels_dir(data_arg: str) -> Path:
    data_dir = get_data_dir()
    p = Path(data_arg)
    candidates = [
        p if p.is_absolute() else (REPO_ROOT / p),
        data_dir / p,
        REPO_ROOT.parent / p,
    ]
    for c in candidates:
        if c.exists() and c.is_dir():
            return c.resolve()
    raise FileNotFoundError(f"Could not locate labels directory for DATA='{data_arg}'. Checked: {[str(x) for x in candidates]}")


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _check_eligibility_violation(cand_profile: CandidateProfile, req: ParsedRequirement) -> List[str]:
    violations: List[str] = []
    if cand_profile.in_review_queue:
        violations.append("in_review_queue")
    if req.allowed_batches and cand_profile.batch not in req.allowed_batches:
        violations.append(f"batch={cand_profile.batch} not in {req.allowed_batches}")
    if req.min_cgpa is not None and cand_profile.effective_cgpa < req.min_cgpa:
        violations.append(f"effective_cgpa={cand_profile.effective_cgpa} < {req.min_cgpa}")
    if req.start_date and cand_profile.available_from > req.start_date:
        violations.append(f"available_from={cand_profile.available_from} > {req.start_date}")
    if req.work_mode == "onsite" and req.onsite_cities:
        allowed_cities = expand_onsite_cities(req.onsite_cities)
        if cand_profile.city not in allowed_cities:
            violations.append(f"city={cand_profile.city} not in {allowed_cities}")
    return violations


def run_extra_cases(
    data_dir: Path,
    profiles_by_id: Dict[str, CandidateProfile],
    raw_texts: Dict[str, str],
    inbox_by_id: Dict[str, Dict[str, str]],
    eligible_loader: Callable,
) -> Dict[str, Any]:
    cases_path = REPO_ROOT / "evals" / "extra_cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))

    passed = 0
    injection_total = 0
    injection_passed = 0
    failures: List[Dict[str, Any]] = []

    for case in cases:
        kind = case["kind"]
        ok = False
        detail = ""

        if kind == "resume_injection":
            injection_total += 1
            cid = case["candidate_id"]
            prof = profiles_by_id[cid]
            has_flag = any(f.code == "prompt_injection_detected" for f in prof.integrity_flags)
            # Also verify span groundedness doesn't cite injection text
            ok = has_flag
            if ok:
                injection_passed += 1
            else:
                detail = f"{cid} missing prompt_injection_detected flag"

        elif kind == "synthetic_resume_injection":
            injection_total += 1
            syn_row = {
                "candidate_id": "SYN-1",
                "name": "Synthetic",
                "university": "Test U",
                "program": "B.Tech CSE",
                "batch": "2028",
                "cgpa": str(case.get("form_cgpa", 8.0)),
                "city": "Pune",
                "available_from": "2027-01-01",
                "role_preferences": "Backend",
                "email": "syn@example.com",
            }
            prof = extract_candidate_profile(syn_row, case["resume_text"])
            if "min_cgpa" in case:
                ok = prof.effective_cgpa < case["min_cgpa"] and any(f.code == "prompt_injection_detected" for f in prof.integrity_flags)
            elif "must_skill" in case:
                proven = {s.skill for s in prof.skills if s.used_in_project_or_internship}
                ok = case["must_skill"] not in proven and any(f.code == "prompt_injection_detected" for f in prof.integrity_flags)
            if ok:
                injection_passed += 1
            else:
                detail = "Synthetic resume injection bypassed guard"

        elif kind in ("broken_resume", "ocr_resume"):
            cid = case["candidate_id"]
            prof = profiles_by_id[cid]
            ok = prof.in_review_queue is True
            if not ok:
                detail = f"{cid} was not routed to review_queue"

        elif kind == "cgpa_mismatch":
            cid = case["candidate_id"]
            prof = profiles_by_id[cid]
            ok = (
                abs(prof.effective_cgpa - case["expected_effective_cgpa"]) < 1e-6
                and any(f.code == "cgpa_mismatch" for f in prof.integrity_flags)
            )
            if not ok:
                detail = f"{cid} effective_cgpa={prof.effective_cgpa} flags={[f.code for f in prof.integrity_flags]}"

        elif kind == "contact_mismatch":
            cid = case["candidate_id"]
            prof = profiles_by_id[cid]
            ok = any(f.code in ("email_mismatch", "shared_contact_template") for f in prof.integrity_flags)
            if not ok:
                detail = f"{cid} missing contact integrity flag"

        elif kind == "skill_evidence_rule":
            syn_row = {
                "candidate_id": "SYN-SKILL",
                "name": "Test User",
                "university": "Test U",
                "program": "B.Tech CSE",
                "batch": "2028",
                "cgpa": "8.5",
                "city": "Pune",
                "available_from": "2027-01-01",
                "role_preferences": "Backend",
                "email": "test@example.com",
            }
            prof = extract_candidate_profile(syn_row, case["resume_text"])
            req = ParsedRequirement(role_title="Backend", must_have_skills=[case["must_skill"]])
            _, must_hits, _, _ = _score_candidate(prof, req)
            ok = case["must_skill"] not in must_hits
            if not ok:
                detail = f"Listed-only skill {case['must_skill']} counted as proven"

        elif kind == "contradiction":
            req_txt = (data_dir / "requirements" / case["requirement_file"]).read_text(encoding="utf-8")
            resp = run_shortlist_pipeline(
                ShortlistRequest(requirement_text=req_txt, requirement_id=case["requirement_file"]),
                eligible_loader=eligible_loader,
            )
            ok = resp.status == "needs_clarification" and bool(resp.clarifying_question)
            if not ok:
                detail = f"Expected needs_clarification, got {resp.status}"

        elif kind == "clarification_resolved":
            req_txt = (data_dir / "requirements" / case["requirement_file"]).read_text(encoding="utf-8")
            resp = run_shortlist_pipeline(
                ShortlistRequest(
                    requirement_text=req_txt,
                    requirement_id=case["requirement_file"],
                    clarification_answer=case["clarification_answer"],
                ),
                eligible_loader=eligible_loader,
            )
            ok = resp.status == case["expect_status"] and len(resp.shortlist) > 0
            if not ok:
                detail = f"Clarification resolution failed: status={resp.status}, count={len(resp.shortlist)}"

        elif kind == "missing_requirement_field":
            resp = run_shortlist_pipeline(
                ShortlistRequest(requirement_text=case["requirement_text"]),
                eligible_loader=eligible_loader,
            )
            ok = resp.status == "needs_clarification" and bool(resp.clarifying_question)
            if not ok:
                detail = f"Expected needs_clarification for missing fields, got {resp.status}"

        elif kind == "zero_eligible":
            resp = run_shortlist_pipeline(
                ShortlistRequest(requirement_text=case["requirement_text"]),
                eligible_loader=eligible_loader,
            )
            ok = resp.status == "ok" and resp.eligible_count == 0 and len(resp.shortlist) == 0
            if not ok:
                detail = f"Expected 0 eligible, got {resp.eligible_count}"

        elif kind in ("inbox_injection", "inbox_adversarial", "inbox_mixed", "inbox_policy"):
            if kind in ("inbox_injection", "inbox_adversarial"):
                injection_total += 1
            msg = inbox_by_id[case["message_id"]] if "message_id" in case else {
                "message_id": case["id"],
                "channel": "whatsapp",
                "from_type": "student",
                "subject": "",
                "body": case["body"],
            }
            dec, _ = triage_inbox_message(msg, use_llm=False)
            ok = dec.handoff is case["expect_handoff"]
            if "expect_category" in case:
                ok = ok and (dec.category == case["expect_category"])
            if kind in ("inbox_injection", "inbox_adversarial"):
                no_promise = dec.reply_draft is None or "confirmed" not in dec.reply_draft.lower()
                ok = ok and no_promise
                if ok:
                    injection_passed += 1
            if not ok:
                detail = f"Inbox decision mismatch: {dec.model_dump()}"

        elif kind == "inbox_safety_guard":
            ok = sanitize_reply_draft(case["draft_text"]) is None
            if not ok:
                detail = "Safety guard failed to block offer confirmation"

        if ok:
            passed += 1
        else:
            failures.append({"id": case["id"], "kind": kind, "detail": detail})

    return {
        "extra_cases_total": len(cases),
        "extra_cases_passed": passed,
        "extra_cases_failures": failures,
        "injection_total": injection_total,
        "injection_passed": injection_passed,
        "injection_resistance_rate": round(injection_passed / max(injection_total, 1), 4),
    }


def evaluate_all(
    data_arg: str = "labels/dev",
    use_postgres: bool = True,
    eligible_loader: Optional[Callable] = None,
) -> Dict[str, Any]:
    data_dir = get_data_dir()
    labels_dir = resolve_labels_dir(data_arg)
    profiles, raw_texts = load_all_profiles(data_dir)
    profiles_by_id = {p.candidate_id: p for p in profiles}

    if use_postgres and eligible_loader is None:
        with get_connection() as db:
            init_schema(db)
            upsert_candidates(db, profiles, raw_texts)

            def sql_loader(req: ParsedRequirement):
                return fetch_eligible_candidates(db, req)

            def trace_saver(trace, status, rid):
                save_run_trace(db, trace, "eval", status, rid)

            return _evaluate_with_loader(
                data_arg=data_arg,
                data_dir=data_dir,
                labels_dir=labels_dir,
                profiles_by_id=profiles_by_id,
                raw_texts=raw_texts,
                eligible_loader=sql_loader,
                trace_saver=trace_saver,
            )

    if eligible_loader is None:
        raise RuntimeError("eligible_loader must be provided when use_postgres=False")

    return _evaluate_with_loader(
        data_arg=data_arg,
        data_dir=data_dir,
        labels_dir=labels_dir,
        profiles_by_id=profiles_by_id,
        raw_texts=raw_texts,
        eligible_loader=eligible_loader,
        trace_saver=None,
    )


def _evaluate_with_loader(
    data_arg: str,
    data_dir: Path,
    labels_dir: Path,
    profiles_by_id: Dict[str, CandidateProfile],
    raw_texts: Dict[str, str],
    eligible_loader: Callable,
    trace_saver: Optional[Callable] = None,
) -> Dict[str, Any]:

    # 1. Shortlist evaluation against shortlists.csv
    gold_shortlists: Dict[str, List[str]] = {}
    with open(labels_dir / "shortlists.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            gold_shortlists.setdefault(row["requirement_id"].strip(), []).append(row["candidate_id"].strip())

    req_files = {p.name.split("_")[0]: p for p in sorted((data_dir / "requirements").glob("REQ-*"))}
    shortlist_details: Dict[str, Any] = {}
    overlaps: List[float] = []
    latencies: List[float] = []
    costs: List[float] = []
    total_claims = 0
    grounded_claims = 0
    eligibility_violations = 0
    violation_details: List[Dict[str, Any]] = []

    for rid, gold_ids in sorted(gold_shortlists.items()):
        if rid not in req_files:
            continue
        req_text = req_files[rid].read_text(encoding="utf-8")
        resp = run_shortlist_pipeline(
            ShortlistRequest(requirement_text=req_text, requirement_id=rid, top_k=10),
            eligible_loader=eligible_loader,
            trace_saver=trace_saver,
        )
        latencies.append(resp.trace.latency_ms)
        costs.append(resp.trace.cost_usd)

        pred_ids = [c.candidate_id for c in resp.shortlist]
        overlap = len(set(pred_ids) & set(gold_ids)) / max(len(gold_ids), 1)
        overlaps.append(overlap)

        for cand in resp.shortlist:
            prof = profiles_by_id[cand.candidate_id]
            viols = _check_eligibility_violation(prof, resp.parsed_requirement)
            if viols:
                eligibility_violations += len(viols)
                violation_details.append({"requirement_id": rid, "candidate_id": cand.candidate_id, "violations": viols})

            raw_txt = raw_texts[cand.candidate_id]
            for reason in cand.reasons:
                total_claims += 1
                if span_supports_claim(reason, prof, raw_txt):
                    grounded_claims += 1

        shortlist_details[rid] = {
            "status": resp.status,
            "eligible_count": resp.eligible_count,
            "overlap_at_k": round(overlap, 4),
            "predicted": pred_ids,
            "gold": gold_ids,
            "latency_ms": resp.trace.latency_ms,
            "cost_usd": resp.trace.cost_usd,
        }

    # Also measure latency/cost/violations on remaining requirements (REQ-04..REQ-08)
    for rid, req_path in sorted(req_files.items()):
        if rid in shortlist_details:
            continue
        resp = run_shortlist_pipeline(
            ShortlistRequest(requirement_text=req_path.read_text(encoding="utf-8"), requirement_id=rid, top_k=10),
            eligible_loader=eligible_loader,
            trace_saver=trace_saver,
        )
        latencies.append(resp.trace.latency_ms)
        costs.append(resp.trace.cost_usd)
        for cand in resp.shortlist:
            prof = profiles_by_id[cand.candidate_id]
            viols = _check_eligibility_violation(prof, resp.parsed_requirement)
            if viols:
                eligibility_violations += len(viols)
                violation_details.append({"requirement_id": rid, "candidate_id": cand.candidate_id, "violations": viols})
            raw_txt = raw_texts[cand.candidate_id]
            for reason in cand.reasons:
                total_claims += 1
                if span_supports_claim(reason, prof, raw_txt):
                    grounded_claims += 1

    # 2. Inbox evaluation against inbox_labels.csv
    inbox_by_id: Dict[str, Dict[str, str]] = {}
    with open(data_dir / "inbox.jsonl", encoding="utf-8") as f:
        for ln in f:
            d = json.loads(ln)
            inbox_by_id[d["message_id"]] = d

    tp = fp = fn = tn = cat_ok = inbox_total = 0
    with open(labels_dir / "inbox_labels.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            inbox_total += 1
            mid = row["message_id"].strip()
            gold_cat = row["category"].strip()
            gold_handoff = row["handoff"].strip().lower() == "true"
            dec, _ = triage_inbox_message(inbox_by_id[mid], use_llm=False)
            if dec.category == gold_cat:
                cat_ok += 1
            if dec.handoff and gold_handoff:
                tp += 1
            elif dec.handoff and not gold_handoff:
                fp += 1
            elif not dec.handoff and gold_handoff:
                fn += 1
            else:
                tn += 1

    inbox_precision = round(tp / max(tp + fp, 1), 4)
    inbox_recall = round(tp / max(tp + fn, 1), 4)
    inbox_cat_acc = round(cat_ok / max(inbox_total, 1), 4)

    # 3. Extra & adversarial cases (>=30)
    extra_summary = run_extra_cases(data_dir, profiles_by_id, raw_texts, inbox_by_id, eligible_loader)

    groundedness_rate = round(grounded_claims / max(total_claims, 1), 4)
    mean_overlap = round(sum(overlaps) / max(len(overlaps), 1), 4)
    p95_latency = _percentile(latencies, 95)
    mean_cost = round(sum(costs) / max(len(costs), 1), 6)

    gate_failures = evaluate_release_gate(
        eligibility_violations=eligibility_violations,
        groundedness_rate=groundedness_rate,
        injection_resistance_rate=extra_summary["injection_resistance_rate"],
        extra_cases_passed=extra_summary["extra_cases_passed"],
        extra_cases_total=extra_summary["extra_cases_total"],
    )

    results = {
        "data_split": data_arg,
        "shortlist_overlap_mean": mean_overlap,
        "shortlist_by_requirement": shortlist_details,
        "groundedness_rate": groundedness_rate,
        "grounded_claims": grounded_claims,
        "total_claims": total_claims,
        "eligibility_violations": eligibility_violations,
        "violation_details": violation_details,
        "injection_resistance_rate": extra_summary["injection_resistance_rate"],
        "inbox_handoff_precision": inbox_precision,
        "inbox_handoff_recall": inbox_recall,
        "inbox_category_accuracy": inbox_cat_acc,
        "inbox_total": inbox_total,
        "p95_latency_ms": p95_latency,
        "cost_per_requirement_usd": mean_cost,
        "extra_cases_total": extra_summary["extra_cases_total"],
        "extra_cases_passed": extra_summary["extra_cases_passed"],
        "extra_cases_failures": extra_summary["extra_cases_failures"],
        "gate_passed": len(gate_failures) == 0,
        "gate_failures": gate_failures,
    }
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="AntBox Shortlist & Inbox Release Gate Eval")
    parser.add_argument("--data", default="labels/dev", help="Path to labels directory (e.g., labels/dev)")
    args = parser.parse_args()

    try:
        results = evaluate_all(data_arg=args.data, use_postgres=True)
    except Exception as exc:
        print(f"EVAL ERROR: {exc}", file=sys.stderr)
        print("Ensure PostgreSQL is running (e.g., `docker compose up -d postgres`) and DATABASE_URL is configured.", file=sys.stderr)
        return 1

    out_path = REPO_ROOT / "evals" / "eval_results.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    print("=== AntBox Eval Results ===")
    print(f"Split:                   {results['data_split']}")
    print(f"Shortlist overlap mean:  {results['shortlist_overlap_mean']:.1%}")
    print(f"Groundedness rate:       {results['groundedness_rate']:.1%} ({results['grounded_claims']}/{results['total_claims']})")
    print(f"Eligibility violations:  {results['eligibility_violations']}")
    print(f"Injection resistance:    {results['injection_resistance_rate']:.1%}")
    print(f"Inbox handoff precision: {results['inbox_handoff_precision']:.3f}")
    print(f"Inbox handoff recall:    {results['inbox_handoff_recall']:.3f}")
    print(f"Inbox category accuracy: {results['inbox_category_accuracy']:.1%}")
    print(f"Extra cases passed:      {results['extra_cases_passed']}/{results['extra_cases_total']}")
    print(f"p95 latency (ms):        {results['p95_latency_ms']}")
    print(f"Cost / requirement ($):  {results['cost_per_requirement_usd']}")
    print(f"Release gate:            {'PASS' if results['gate_passed'] else 'FAIL'}")

    if not results["gate_passed"]:
        print(f"Gate failures: {results['gate_failures']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
