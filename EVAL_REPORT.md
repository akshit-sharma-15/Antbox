# Evaluation Report

## 1. Three Trace Failures Caught & Fixed

### Failure 1: Batch Year Leakage from Start-Date Line (`REQ-01`)
- **Trace**: `parse_requirement` on `REQ-01_jd.md` produced `allowed_batches=[2027, 2028]`, causing `sql_hard_eligibility` to return `151` candidates instead of `117` and placing five `2027`-batch candidates (`S0272`, `S0283`, `S0163`, `S0024`, `S0252`) in the top-10 shortlist despite the rule `"2028 batch only."`.
- **Root Cause**: The batch regex `\b(202[5-9])\b` scanned the whole requirement text and matched `2027` inside `"- Available to start by 11 January 2027."`.
- **Fix**: Updated `_extract_batches()` in `app/requirements.py` to strip email headers, strip full date phrases (`DD Month YYYY`), and strip start-date clauses before extracting graduation batch years.
- **Regression Eval Case**: `tests/test_eligibility_and_shortlist.py::test_req01_batch_excludes_2027` (and `eligibility_violations == 0` gate in `evals/run_eval.py`).

### Failure 2: Email `Date:` Header Overriding Cohort `start_date` (`REQ-02`, `REQ-05`, `REQ-08`)
- **Trace**: `parse_requirement` on `REQ-02_email.eml` and `REQ-05_email.eml` extracted `start_date="2026-12-07"`, causing `sql_hard_eligibility` (`available_from <= '2026-12-07'`) to return `eligible_count=0` and an empty shortlist.
- **Root Cause**: `_parse_date_phrase()` matched `Date: Mon, 7 Dec 2026` in the email transport header before reaching `"Start date is 18 January"` in the email body.
- **Fix**: Added `_strip_email_headers()` (`From:`, `To:`, `Date:`, `Cc:`, `Bcc:`, and `>` quoted replies) and scoped `_parse_date_phrase()` to lines mentioning `start`, `available`, or `join`.
- **Regression Eval Case**: `tests/test_eval_harness.py::test_eval_harness_passes_release_gate` (`REQ-02` overlap `100%`, `REQ-05` overlap `100%`).

### Failure 3: Missed Escalation & Document Patterns in Inbox Triage (`M013`, `M042`, `M075`)
- **Trace**: Running `triage_inbox_message` on `labels/dev/inbox_labels.csv` misclassified `M013`/`M018`/`M068` (`"Your team told me I was selected and now says I am not"`) and `M042`/`M067`/`M088`/`M115` (`"Can you tell me why <Name> got shortlisted and I did not?"`) as `other` with `handoff=false`, dropping dev handoff recall from `1.000` to `0.794`.
- **Root Cause**: Escalation keyword rules checked for explicit `"complaint"` / `"classmate"` phrases and missed selection-reversal complaints and peer shortlist comparisons.
- **Fix**: Added deterministic rules in `app/inbox.py` for selection-reversal complaints, `why <name> got shortlisted` peer comparisons, and `"attaching"` / `"college id"` document submissions.
- **Regression Eval Case**: `evals/run_eval.py` dev inbox evaluation (`inbox_handoff_precision=1.000`, `inbox_handoff_recall=1.000`, `inbox_category_accuracy=100%`) plus `evals/extra_cases.json` (`EC-28`..`EC-36`).

## 2. Steps That Did Not Need an LLM (Cost & Latency Saved)
1. **Resume Extraction & Integrity Checks (`app/extraction.py`)**: All 300 resumes follow structured headings (`EDUCATION`, `SKILLS`, `EXPERIENCE`, `PROJECTS`). Deterministic parsing + regex/alias matching extracts exact verbatim spans, detects empty/OCR-broken resumes (`13` routed to `review_queue`), flags CGPA mismatches (`20`), flags shared/mismatched contact templates (`18` email mismatches, `14` shared template pairs), and neutralizes prompt injections (`6`) in ~25 ms total with `$0.00` LLM cost (saving ~300 LLM calls and several minutes of free-tier rate-limited latency).
2. **Hard Eligibility Filtering (`app/db.py`)**: Batch, `LEAST(form_cgpa, resume_cgpa)` CGPA cutoff, `available_from`, and twin-city on-site location filtering execute purely in PostgreSQL SQL (`WHERE in_review_queue = FALSE AND ...`) with `0` LLM calls and zero eligibility-leak risk.
3. **Deterministic Inbox Policy & Injection Guard (`app/inbox.py`)**: Policy-mandated escalations (stipend/offer negotiation, complaints, about another student, personal/medical, and mixed-intent messages) plus prompt-injection detection execute deterministically in <1 ms per message at `$0.00` cost, reserving LLM calls only for optional ambiguous `"other"` messages or optional top-K prose polishing.
