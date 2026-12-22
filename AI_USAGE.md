# AI Usage Log

## Tools Used
- **Antigravity (Gemini Hydrogen High)** inside the local workspace was used to refactor the existing FastAPI/Pydantic starter repository into the AntBox layout (`app/`, `prompts/`, `evals/`, `tests/`), remove unrelated legacy modules (React frontend, ReportLab PDF builder, SMTP mailer, LangGraph HR PDF pipeline), write deterministic extraction/SQL eligibility/inbox triage code, and generate the 36-case adversarial evaluation suite (`evals/extra_cases.json`).

## Where the AI Tool Was Wrong & How It Was Caught
1. **Batch-year & email header date leakage in requirement parsing**:
   - **What went wrong**: The initial deterministic requirement parser matched all 4-digit years (`202[5-9]`) and date phrases across the full requirement text. As a result, `"Available to start by 11 January 2027"` caused `2027` to be added to `REQ-01`'s `allowed_batches` (`2028 batch only`), and the email header `"Date: Mon, 7 Dec 2026"` caused `REQ-02`, `REQ-05`, and `REQ-08` to parse `start_date = 2026-12-07`, filtering out all 300 candidates (`eligible = 0`).
   - **How it was caught**: Running the shortlist pipeline against `labels/dev/shortlists.csv` showed 0 eligible candidates on email requirements (`REQ-02`, `REQ-05`) and 5 `batch=2027` eligibility leaks on `REQ-01`.
   - **Fix**: Stripped email transport headers (`From:`, `To:`, `Date:`) and quoted replies before parsing `start_date` and `allowed_batches`, and scoped `start_date` extraction to lines mentioning `start`/`available`/`join`.
2. **Inbox pattern gaps on dev labels**:
   - **What went wrong**: The initial inbox classifier missed `"Your team told me I was selected and now says I am not"` (`complaint`), `"Can you tell me why <Name> got shortlisted and I did not"` (`about_another_student`), and `"Attaching my updated resume and college ID"` (`document_submission`), lowering dev handoff recall from `1.000` to `0.794`.
   - **How it was caught**: Running the inbox evaluation harness against `labels/dev/inbox_labels.csv` printed the exact 9 mismatched messages (`FN` and category mismatches).
   - **Fix**: Added explicit rules for unfulfilled selection complaints, peer shortlist comparisons, and attached resume/ID submissions, raising dev handoff precision/recall to `1.000`/`1.000` and category accuracy to `60/60`.
