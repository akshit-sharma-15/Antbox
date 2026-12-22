import json
import time
import uuid
from typing import Dict, List, Optional, Tuple

from app.config import load_prompt
from app.db import fetch_eligible_candidates, get_connection, save_run_trace
from app.extraction import sanitize_resume_text
from app.llm.provider import clean_json_string, llm_provider
from app.requirements import parse_requirement
from app.schemas import (
    CandidateProfile,
    ParsedRequirement,
    ReasonWithSpan,
    RunTrace,
    ShortlistCandidate,
    ShortlistRequest,
    ShortlistResponse,
    TraceStep,
)


def _score_candidate(profile: CandidateProfile, req: ParsedRequirement) -> Tuple[float, List[str], List[str], List[ReasonWithSpan]]:
    """
    Deterministic ranking grounded in verified project/internship usage and sprint evidence.
    Skills listed ONLY in SKILLS section (not demonstrated in projects/experience) do not count.
    """
    proven_by_skill = {
        s.skill: s
        for s in profile.skills
        if s.used_in_project_or_internship
    }
    all_listed_skills = {s.skill for s in profile.skills}

    matched_must: List[str] = []
    matched_nice: List[str] = []
    reasons: List[ReasonWithSpan] = []

    for skill in req.must_have_skills:
        ev = proven_by_skill.get(skill)
        if ev is not None:
            matched_must.append(skill)
            reasons.append(
                ReasonWithSpan(
                    claim=f"Demonstrated must-have skill '{skill}' in {ev.section}.",
                    source="resume",
                    span=ev.span,
                )
            )

    listed_nice_tiebreak = 0
    for skill in req.nice_to_have_skills:
        ev = proven_by_skill.get(skill)
        if ev is not None:
            matched_nice.append(skill)
            reasons.append(
                ReasonWithSpan(
                    claim=f"Demonstrated nice-to-have skill '{skill}' in {ev.section}.",
                    source="resume",
                    span=ev.span,
                )
            )
        elif skill in all_listed_skills:
            listed_nice_tiebreak += 1

    sprint_pts = float(profile.sprint_score) if profile.sprint_score is not None else 50.0
    note_penalty = 0.0
    if profile.sprint_note:
        note_low = profile.sprint_note.lower()
        if any(k in note_low for k in ("could not explain", "core feature missing")):
            note_penalty = 35.0
        reasons.append(
            ReasonWithSpan(
                claim=f"{profile.sprint_name or 'Career sprint'} score {profile.sprint_score}: {profile.sprint_note}",
                source="sprint_note",
                span=profile.sprint_note,
            )
        )

    # Primary: must-have hits, Secondary: nice-to-have hits, Tertiary: sprint score & note quality,
    # Tie-breakers: project breadth, listed nice-to-have skills, and effective CGPA
    score = (
        len(matched_must) * 100.0
        + len(matched_nice) * 20.0
        + sprint_pts * 0.5
        - note_penalty
        + len(profile.projects) * 1.5
        + listed_nice_tiebreak * 2.0
        + profile.effective_cgpa
    )
    return round(score, 3), matched_must, matched_nice, reasons


def _verify_reasons_grounded(
    reasons: List[ReasonWithSpan],
    raw_text: str,
    sprint_note: Optional[str],
) -> List[ReasonWithSpan]:
    """Enforce 'No span, no claim': keep only reasons whose span exists verbatim in the source."""
    verified: List[ReasonWithSpan] = []
    for r in reasons:
        if not r.span or not r.span.strip():
            continue
        if r.source == "resume" and r.span in raw_text:
            verified.append(r)
        elif r.source == "sprint_note" and sprint_note and r.span in sprint_note:
            verified.append(r)
    return verified


def rank_eligible_candidates(
    eligible: List[CandidateProfile],
    raw_texts: Dict[str, str],
    req: ParsedRequirement,
    top_k: int = 10,
    use_llm_rerank: bool = False,
) -> Tuple[List[ShortlistCandidate], int, int, int, float]:
    """Rank SQL-eligible candidates deterministically, with optional LLM reason polishing over top-K."""
    scored = []
    for p in eligible:
        score, must_hits, nice_hits, reasons = _score_candidate(p, req)
        raw_txt = raw_texts.get(p.candidate_id, "")
        verified_reasons = _verify_reasons_grounded(reasons, raw_txt, p.sprint_note)
        # Ensure at least one grounded span if candidate has projects/internships even with 0 skill hits
        if not verified_reasons and p.projects:
            proj = p.projects[0]
            if proj.span and proj.span in raw_txt:
                verified_reasons.append(
                    ReasonWithSpan(claim=f"Project: {proj.name}", source="resume", span=proj.span)
                )
        scored.append((score, len(must_hits), len(nice_hits), p, must_hits, nice_hits, verified_reasons))

    scored.sort(key=lambda x: (x[0], x[1], x[2], x[3].effective_cgpa), reverse=True)
    top = scored[:top_k]

    llm_calls = 0
    tokens_in = 0
    tokens_out = 0
    cost_usd = 0.0

    # Optional LLM polishing over top-K eligible candidates only (never full corpus, never eligibility)
    if use_llm_rerank and top and llm_provider.provider != "mock" and llm_provider._has_real_key():
        payload = []
        for _, _, _, p, _, _, rlist in top:
            # Only pass minimal verified fields + sanitized snippets (no PII/raw injections)
            payload.append({
                "candidate_id": p.candidate_id,
                "evidence_spans": [r.span for r in rlist if r.source == "resume"],
                "sprint_score": p.sprint_score,
                "sprint_note": p.sprint_note,
            })
        sys_p, usr_t = load_prompt("rank_shortlist_v1.txt")
        user_p = usr_t.format(
            role_title=req.role_title,
            must_have_skills=req.must_have_skills,
            nice_to_have_skills=req.nice_to_have_skills,
            candidates_payload=json.dumps(payload, indent=2),
        )
        # Ensure sanitized prompt has no injection patterns
        user_p, _ = sanitize_resume_text(user_p)
        res = llm_provider.generate(sys_p, user_p, json_mode=True)
        llm_calls += 1
        tokens_in += res.tokens_in
        tokens_out += res.tokens_out
        cost_usd += res.cost_usd
        if not res.used_mock:
            try:
                parsed = json.loads(clean_json_string(res.content))
                by_cid = {item["candidate_id"]: item.get("reasons", []) for item in parsed.get("ranked", []) if isinstance(item, dict)}
                updated_top = []
                for item in top:
                    sc, mh, nh, p, must_h, nice_h, det_reasons = item
                    llm_reasons_raw = by_cid.get(p.candidate_id, [])
                    llm_reasons = []
                    for rr in llm_reasons_raw:
                        if isinstance(rr, dict) and rr.get("claim") and rr.get("span") and rr.get("source") in ("resume", "sprint_note"):
                            llm_reasons.append(ReasonWithSpan(claim=rr["claim"], source=rr["source"], span=rr["span"]))
                    verified = _verify_reasons_grounded(llm_reasons, raw_texts.get(p.candidate_id, ""), p.sprint_note)
                    updated_top.append((sc, mh, nh, p, must_h, nice_h, verified or det_reasons))
                top = updated_top
            except Exception:
                pass

    results: List[ShortlistCandidate] = []
    for idx, (sc, _, _, p, must_h, nice_h, reasons) in enumerate(top, start=1):
        warnings = [f"[{fl.code}] {fl.detail}" for fl in p.integrity_flags if fl.severity == "warning"]
        results.append(
            ShortlistCandidate(
                rank=idx,
                candidate_id=p.candidate_id,
                name=p.name,
                score=sc,
                effective_cgpa=p.effective_cgpa,
                batch=p.batch,
                city=p.city,
                available_from=p.available_from,
                matched_must_have=must_h,
                matched_nice_to_have=nice_h,
                sprint_score=p.sprint_score,
                reasons=reasons,
                integrity_warnings=warnings,
            )
        )
    return results, llm_calls, tokens_in, tokens_out, cost_usd


def run_shortlist_pipeline(
    request: ShortlistRequest,
    eligible_loader=None,
    trace_saver=None,
    use_llm: bool = False,
) -> ShortlistResponse:
    """
    Execute the end-to-end Shortlist Agent:
    1. Parse requirement & check contradictions/missing critical fields.
    2. If ambiguous/contradictory, stop and return one clarifying question.
    3. Apply hard eligibility in PostgreSQL SQL BEFORE any LLM call.
    4. Rank eligible candidates with verbatim span citations.
    5. Record full RunTrace (tools, tokens, latency, cost).
    """
    t_start = time.perf_counter()
    trace_id = str(uuid.uuid4())
    tools_called: List[str] = []
    steps: List[TraceStep] = []
    llm_calls = 0
    tokens_in = 0
    tokens_out = 0
    cost_usd = 0.0

    # Step 1: Parse requirement
    t0 = time.perf_counter()
    parsed_req, req_llm = parse_requirement(
        request.requirement_text,
        clarification_answer=request.clarification_answer,
        use_llm=use_llm,
    )
    tools_called.append("parse_requirement")
    if req_llm and not req_llm.used_mock:
        llm_calls += 1
        tokens_in += req_llm.tokens_in
        tokens_out += req_llm.tokens_out
        cost_usd += req_llm.cost_usd
    steps.append(
        TraceStep(
            step="parse_requirement",
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            detail=f"Parsed role='{parsed_req.role_title}', contradictions={len(parsed_req.contradictions)}, missing={parsed_req.missing_critical_fields}",
        )
    )

    # Stop early with 1 clarifying question if contradiction or missing critical constraint
    if parsed_req.contradictions or parsed_req.missing_critical_fields:
        total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        trace = RunTrace(
            trace_id=trace_id,
            tools_called=tools_called,
            llm_calls=llm_calls,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=total_ms,
            cost_usd=cost_usd,
            steps=steps,
        )
        if trace_saver:
            trace_saver(trace, "needs_clarification", request.requirement_id)
        return ShortlistResponse(
            status="needs_clarification",
            clarifying_question=parsed_req.clarifying_question,
            parsed_requirement=parsed_req,
            eligible_count=0,
            review_queue_count=0,
            shortlist=[],
            trace=trace,
        )

    # Step 2: SQL hard eligibility gate
    t1 = time.perf_counter()
    if eligible_loader is not None:
        eligible_profiles, raw_texts, review_queue_count = eligible_loader(parsed_req)
    else:
        with get_connection() as conn:
            eligible_profiles, raw_texts, review_queue_count = fetch_eligible_candidates(conn, parsed_req)
    tools_called.append("sql_hard_eligibility")
    steps.append(
        TraceStep(
            step="sql_hard_eligibility",
            duration_ms=round((time.perf_counter() - t1) * 1000.0, 2),
            detail=f"Eligible={len(eligible_profiles)}, review_queue={review_queue_count}",
        )
    )

    # Step 3: Rank & cite spans
    t2 = time.perf_counter()
    shortlist, r_calls, r_in, r_out, r_cost = rank_eligible_candidates(
        eligible_profiles,
        raw_texts,
        parsed_req,
        top_k=request.top_k,
        use_llm_rerank=use_llm,
    )
    tools_called.append("rank_and_cite_spans")
    llm_calls += r_calls
    tokens_in += r_in
    tokens_out += r_out
    cost_usd += r_cost
    steps.append(
        TraceStep(
            step="rank_and_cite_spans",
            duration_ms=round((time.perf_counter() - t2) * 1000.0, 2),
            detail=f"Shortlisted {len(shortlist)} candidate(s) with verbatim spans",
        )
    )

    total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    trace = RunTrace(
        trace_id=trace_id,
        tools_called=tools_called,
        llm_calls=llm_calls,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        latency_ms=total_ms,
        cost_usd=cost_usd,
        steps=steps,
    )
    if trace_saver:
        trace_saver(trace, "ok", request.requirement_id)
    elif eligible_loader is None:
        try:
            with get_connection() as conn:
                save_run_trace(conn, trace, "/shortlist", "ok", request.requirement_id)
        except Exception:
            pass

    return ShortlistResponse(
        status="ok",
        clarifying_question=None,
        parsed_requirement=parsed_req,
        eligible_count=len(eligible_profiles),
        review_queue_count=review_queue_count,
        shortlist=shortlist,
        trace=trace,
    )
