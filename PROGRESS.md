# VendorGuard AI — Progress Tracker

Last updated: 2 December 2026 (Asia/Calcutta)

## Current status

- VendorGuard AI V2 Phases 1–4 plus the Case Study Demo Scenarios console are complete locally.
- Added the **Demo scenarios** view (`src/ui/demo.py`, `src/services/demo.py`), reusable scenario catalog (`tests/fixtures/scenarios.json`) and synthetic fixtures (`degraded_gst_scan.pdf`, `horizon_*.pdf`), demo-session isolation (`005_demo_scenarios.sql`), live applicable stage tracker, **Open Assistant** workflow handoff with explicit demo convenience pre-fill/upload controls, and enhanced **Run dashboard** / **Verification report** metrics (`total_applications`, `failed_runs`, origin distinction, processing duration, extraction methods, and re-executed checks).
- Fixed selective re-verification to skip unchanged document extraction on field-only corrections, mapped check failures to `affected_field` for assistant/UI targeting, and enabled Vision LLM escalation when `PDF_OCR_LOW_CONFIDENCE` or `OCR_UNAVAILABLE` occurs with Vision configured.

- Overall state: Fast local suite passes (`115 passed, 4 deselected in 25.82s`) covering validation, extraction, decision precedence, persistence, HITL resolution, conversational assistant, database configuration/connection handling, and all five Demo Scenarios through real LangGraph execution with mocked LLM boundaries.
- Current phase: Demo Scenarios implementation complete; Neon schema and migrations `001`–`005` initialized.
- Latest completed work: Built Demo Scenarios UI, synthetic fixtures, demo isolation schema/migration, live stage view, assistant integration, dashboard enhancements, and scenario tests; increased default `database_timeout_seconds` to `30`, bounded pool `connect_timeout`, switched `scripts/init_db.py` and `scripts/migrate_db.py` to direct `connect_database`, and ran `scripts.init_db` against Neon.
- Next task: Run a live Streamlit + OpenRouter walkthrough using the live demo checklist.

## Phase tracking

| Phase | Scope | Status | Evidence / next action |
|---|---|---|---|
| Planning | Requirements, architecture, rules, phased plan | Complete | `PLAN.md` created and repository structure confirmed. |
| 0 | Confirm rubric and freeze scope | Blocked | `CASE_STUDY.pdf` is not currently present; add and review it. |
| 1 | Project skeleton, configuration, database | Complete | PostgreSQL connectivity, isolated schema initialization, and repository round trip verified. |
| 2 | Deterministic domain core | Complete | Unit tests cover identifier formats, decision precedence, and missing evidence. |
| 3 | PDF and LLM extraction vertical slice | Blocked | Mocked HTTP tests pass. The current model advertises strict structured-output support, but an authenticated live extraction has not passed. |
| 4 | Happy-path LangGraph and persistence | Blocked | PostgreSQL workflow tests pass with mocked output. The live run persisted `PENDING` because the provider rejected extraction. |
| 5 | Streamlit demonstration UI | Complete | Local server and UI workflow smoke-tested with isolated PostgreSQL and a mocked provider. |
| 6 | Required edge cases and scenario tests | Complete | All five expected outcomes were verified with Streamlit AppTest, real LangGraph and isolated PostgreSQL. The bank evidence assertion passed on retest. |
| 7 | Deployment and reliability pass | In progress | Repository preparation is verified locally; manual Neon provisioning, schema initialization, Streamlit secret configuration, and cloud smoke testing remain. |
| 8 | Submission polish | Not started | README, demo script, clean-install and full-suite checks. |
| 9 | Optional improvements | Deferred | Start only after every P0 acceptance criterion passes. |

Status values: `Not started`, `In progress`, `Blocked`, `Complete`, or `Deferred`.

## Completed work

- [x] Analyzed the supplied project brief.
- [x] Created `PLAN.md` with architecture, workflow, schemas, database design, rules, tests, deployment, phased implementation, and acceptance criteria.
- [x] Updated `PLAN.md` to use the required compact repository structure.
- [x] Created `AGENTS.md` with architecture constraints, coding conventions, testing requirements, and implementation rules.
- [x] Created this progress tracker.
- [x] Added Phase 1 dependencies, settings, environment example, and shared schemas.
- [x] Added PostgreSQL initialization, connection pooling, and repository methods.
- [x] Added logging and sensitive-data masking helpers and documented Phase 1 setup.
- [x] Added policy-configured normalization, form validation, RapidFuzz name matching, document checks, screening, and deterministic decisions.
- [x] Added bounded PDF reading, strict OpenRouter response parsing, source-page evidence checks, and reproducible synthetic PDF fixtures.
- [x] Built typed LangGraph nodes and routing, persisted the audit and report, and added transactional registration and in-app delivery.
- [x] Built the Streamlit console and wired its report and inbox to persisted PostgreSQL records.
- [x] Generated the bank ownership mismatch fixture and verified all five required scenarios. Additional coverage passed for missing documents, bounded extraction failure, duplicates, and incomplete mandatory verification.

## Remaining P0 tasks

- [ ] Review `CASE_STUDY.pdf` and map every rubric/submission requirement.
- [ ] Run the opt-in live OpenRouter smoke test on the synthetic GST certificate.
- [ ] Run the live-provider LangGraph happy path with all three synthetic PDFs.
- [ ] Deploy, perform reliability/privacy checks, and finish submission documentation.

## Test results

| Date/time | Command | Result | Notes |
|---|---|---|---|
| 2 Dec 2026 | `.\.venv-vendor\Scripts\python.exe -m scripts.init_db` | Exit 0 | Applied migrations `001`–`005` against configured Neon PostgreSQL (`17` tables and all `5` `schema_migrations` rows verified). |
| 2 Dec 2026 | `.\.venv-vendor\Scripts\python.exe -m pytest -q tests/test_validation.py tests/test_decision.py tests/test_extraction.py tests/test_persistence.py tests/test_resolution.py tests/test_assistant.py tests/test_demo.py tests/test_database.py tests/test_ui.py -k "not postgres_run_round_trip and not live and not cloud_password" --basetemp=...\scratch\pytest_tmp -rs` | 115 passed, 4 deselected | Fast local regression suite passed after database timeout/CLI connection updates (`tests/test_database.py` now includes timeout and `connect_database` coverage). |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_validation.py tests/test_decision.py tests/test_extraction.py tests/test_persistence.py tests/test_resolution.py tests/test_assistant.py tests/test_demo.py tests/test_database.py tests/test_ui.py -k "not postgres_run_round_trip and not live and not cloud_password" --basetemp=...\scratch\pytest_tmp -rs` | 114 passed, 4 deselected | Full fast regression suite passed after Demo Scenarios implementation (`tests/test_demo.py` verified all 5 scenarios through real LangGraph + `InMemorySaver` + mocked extractor, demo/manual isolation, live stage rows, dashboard filtering, and Open Assistant handoff). Deselected `postgres_run_round_trip`, `live`, `cloud_password` (`AppTest.from_file` sandbox hang), and DB-gated `tests/test_workflow.py`. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_assistant.py --basetemp=...\scratch\pytest_tmp -rs` | 9 passed | Verified tool surface (no approve/reject tools), chat redaction, cross-app denial, mocked LangGraph tool-calling, prompt-injection defense, two-turn confirmed escalation, secure document/field submission, unconfigured fallback, and Streamlit chat/form rendering. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_validation.py tests/test_decision.py tests/test_extraction.py tests/test_persistence.py tests/test_resolution.py tests/test_assistant.py tests/test_database.py tests/test_ui.py -k "not postgres_run_round_trip and not live and not cloud_password" --basetemp=...\scratch\pytest_tmp -rs` | 111 passed, 3 deselected | Fast local regression suite passed after Phase 4 changes. Deselected DB round trip, live OpenRouter, and `cloud_password` AppTest (Streamlit `AppTest.from_file` blocked in the Windows sandbox); `tests/test_workflow.py` (including DB-gated `test_conversational_assistant_feedback_flow`) was skipped as requested. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_extraction.py -rs` | 31 passed, 1 skipped | Verified native/OCR regressions, bounded image rendering, mocked vision escalation, source provenance, vision-only unresolved evidence, and conflict fusion. Live OpenRouter remained opt-in. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_validation.py tests/test_extraction.py tests/test_decision.py tests/test_ui.py -rs` | 89 passed, 1 skipped | Focused validation, extraction, deterministic decision, and UI regression suite passed. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q -rs` | 95 passed, 16 skipped | Full local suite passed; PostgreSQL/workflow tests and live OpenRouter tests gated by configuration were skipped. |
| 2 Dec 2026 | `RUN_CONFIGURED_WORKFLOW_DB=1 ... pytest -q tests/test_workflow.py -k "not live" -rs` | 13 passed, 1 deselected | Real PostgreSQL isolated-schema workflow suite passed with additive extraction-candidate persistence; live workflow was excluded. |
| 2 Dec 2026 | `RUN_CONFIGURED_WORKFLOW_DB=1 ... pytest -q tests/test_workflow.py -k "routes_and_persists and approved" -rs` | 1 passed, 13 deselected | Focused real-PostgreSQL approval rerun confirmed persisted extraction candidates after the explicit report assertion was added. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_persistence.py` | 3 passed | Verified immutable/hash-checked local storage, stable workflow identifiers, encrypted checkpoint recovery after graph reconstruction, and absence of plaintext in serialized checkpoint bytes. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q -rs` | 98 passed, 17 skipped | Full fast local suite passed. Live OpenRouter and configured PostgreSQL workflow/recovery tests were skipped as requested. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_persistence.py tests/test_database.py -k "not postgres_run_round_trip"` | 9 passed, 1 deselected | Fast persistence and database configuration/security tests passed; long PostgreSQL round trip was intentionally excluded. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q tests/test_resolution.py` | 5 passed | Verified issue classification, stale/unauthorized feedback rejection, dependency invalidation, structured correction, and LangGraph interrupt/resume. |
| 2 Dec 2026 | `.venv-vendor\Scripts\python.exe -m pytest -q -rs` | 103 passed, 19 skipped | Full fast local suite passed; live-provider and configured PostgreSQL workflow/HITL tests were skipped as requested. |
| 29 Nov 2026 | `python -m pytest -q` | 4 passed, 1 skipped | Configuration, extraction contract, and masking checks passed. PostgreSQL round-trip skipped because `TEST_DATABASE_URL` was unavailable. |
| 29 Nov 2026 | `$env:PYTHONPATH = (Resolve-Path .venv/phase2-deps).Path` then `python -m pytest -q` | 22 passed, 1 skipped | Phase 2 unit tests passed. PostgreSQL round-trip remains skipped without `TEST_DATABASE_URL`. |
| 29 Nov 2026 | State smoke check and `python -m pytest -q` with the same dependency path | 22 passed, 1 skipped | Verified field descriptions, defaults, collection isolation, and UUID parsing after switching state to Pydantic. |
| 29 Nov 2026 | `python -m scripts.generate_fixtures` and `python -m pytest -q tests/test_extraction.py` with the same dependency path | 22 passed, 1 skipped | Generated GST, PAN, bank, and no-text PDFs. Mocked extraction tests passed. |
| 29 Nov 2026 | `python -m pytest -q -rs` with the same dependency path | 44 passed, 2 skipped | Live OpenRouter smoke and PostgreSQL integration tests skipped. |
| 29 Nov 2026 | `python -m pytest -q -rs` after the LangChain extraction refactor | 48 passed, 2 skipped | Mocked transport verified strict schema, refusal and truncation handling, and retries. An injected Runnable test verified reuse. Live OpenRouter and PostgreSQL remain pending. |
| 29 Nov 2026 | `python -m pytest -q tests/test_database.py` with the configured URL supplied as `TEST_DATABASE_URL` | 5 passed | The isolated PostgreSQL repository round trip passed. |
| 29 Nov 2026 | `python -m pytest -q -rs` with `RUN_CONFIGURED_WORKFLOW_DB=1` and local dependency path | 53 passed, 3 skipped | Five workflow scenarios passed against PostgreSQL in an isolated schema. The suite skipped the separately verified repository round trip and both live OpenRouter tests. |
| 29 Nov 2026 | `python -m pytest -q -rs` with the configured URL supplied as `TEST_DATABASE_URL` | 54 passed, 2 skipped | The `VendorRepository` refactor passed the PostgreSQL round trip and all five workflow scenarios, including finalization rollback. The live OpenRouter tests were skipped. |
| 29 Nov 2026 | `python -m pytest -q tests/test_validation.py tests/test_decision.py tests/test_extraction.py` | 44 passed, 1 skipped | Backend regression tests passed. Live OpenRouter smoke was skipped. |
| 29 Nov 2026 | Local Streamlit server with loopback HTTP requests | 200 / 200 | The app URL and `/_stcore/health` responded successfully. |
| 29 Nov 2026 | `python -m pytest -q -rs tests/test_workflow.py -k streamlit_submission` with `RUN_CONFIGURED_WORKFLOW_DB=1` | 1 passed | Native Streamlit test uploads fed the real graph and isolated PostgreSQL with mocked model responses. Verified approval, actual stage updates, account masking, and report and inbox retrieval from a fresh session. |
| 29 Nov 2026 | `python -m pytest -q -rs tests/test_extraction.py tests/test_workflow.py -k test_live_` with `RUN_LIVE_OPENROUTER=1` and `RUN_CONFIGURED_WORKFLOW_DB=1` | 2 failed | OpenRouter rejected the GST extraction and the workflow's three document requests. The workflow completed as `PENDING` with an inbox notification. A synthetic provider probe confirmed successful key authentication (HTTP 200) and no matching endpoint for strict JSON schema (HTTP 404). |
| 29 Nov 2026 | `python -m pytest -q -rs` with the configured URL supplied as `TEST_DATABASE_URL` | 61 passed, 1 failed, 2 skipped | The bank ownership mismatch correctly returned `PENDING` but its persisted check omitted the redacted evidence marker. Both live tests were run separately. |
| 29 Nov 2026 | `python -m pytest -q -rs tests/test_workflow.py -k 'bank_owner or routes_and_persists and approved'` with `RUN_CONFIGURED_WORKFLOW_DB=1` | 2 passed, 12 deselected | The post-fix bank mismatch and approval tests passed. The persisted evidence marker remains redacted. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q tests/test_validation.py tests/test_decision.py` | 18 passed | Verified specific corrective actions and deterministic decision behavior after the report UI/reset update. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q tests/test_validation.py` | 41 passed | Verified Indian phone normalization/ranges, ASCII-only configurable bank-account bounds, identifiers, email syntax, and required-versus-format errors. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q tests/test_extraction.py` | 28 passed, 1 skipped | Verified text PDFs, local OCR routing for scanned PDFs, page retention, low-confidence/unavailable OCR handling, corrupt content, strict extraction, and evidence checks. Live OpenRouter was skipped. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q tests/test_extraction.py -k "not live"` plus unauthenticated OpenRouter connectivity checks | 28 passed, 1 deselected; HTTP 200 from curl and project Python | Reproduced the reported context without sending document data. Local extraction tests pass and the host/Python environment can reach OpenRouter; authenticated live extraction remains pending after key rotation. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q tests/test_validation.py tests/test_ui.py` | 45 passed | Confirmed blank required fields produce required-value messages rather than format messages, malformed non-empty values produce format messages, and the UI renders the actions correctly. |
| 30 Nov 2026 | Dependency parity check and `.venv-vendor\\Scripts\\python.exe -m pytest -q tests/test_database.py tests/test_ui.py tests/test_extraction.py` | Dependency lists match; 36 passed, 2 skipped | Verified root-level environment secrets, preserved Neon TLS parameters, pre-backend password protection, OCR/extraction behavior, and UI rendering. PostgreSQL and live OpenRouter tests remained opt-in. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q -rs` | 92 passed, 16 skipped | Full local suite passed. Skips were the configured PostgreSQL/workflow integration tests and live OpenRouter tests because external credentials were intentionally not supplied. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q -rs` | 89 passed, 16 skipped | Full local suite passed. PostgreSQL workflow/database and live-provider tests were skipped by their environment gates. |
| 30 Nov 2026 | `RUN_CONFIGURED_WORKFLOW_DB=1 ... pytest -q -rs tests/test_workflow.py` | 12 passed, 1 failed, 1 skipped | The unreadable blank-PDF scenario exposed an OCR routing regression: a page without an image incorrectly required Tesseract and returned `OCR_UNAVAILABLE`. |
| 30 Nov 2026 | `.venv-vendor\\Scripts\\python.exe -m pytest -q tests/test_extraction.py tests/test_validation.py tests/test_ui.py` then configured `pytest -q tests/test_workflow.py -k unreadable` | 73 passed, 1 skipped; 1 passed | Fixed OCR routing to image-only pages and reverified the focused services, UI error renderer, and database-backed unreadable-document workflow. |

## Blockers and risks

| Item | State | Impact | Resolution |
|---|---|---|---|
| Candidate guide unavailable | Blocking Phase 0 | Exact PS-2 rubric and submission requirements cannot be verified. | Add `CASE_STUDY.pdf`, then update the rubric checklist and plan if needed. |
| Live OpenRouter extraction is unverified | Blocking live acceptance | The current free model advertises structured-output support but depends on one provider and the reported run ended in connection failures. | Rotate the exposed key, restart Streamlit, and rerun the documented opt-in smoke test; use a stable structured-output model if failures persist. |

## Decisions and scope changes

| Date | Decision | Reason |
|---|---|---|
| 29 Nov 2026 | Use the user-specified compact `src/` structure. | Keeps the one-day MVP easy to navigate and implement. |
| 29 Nov 2026 | Use deterministic final decisions; restrict the LLM to classification/extraction. | Reliability, explainability, and policy control. |
| 29 Nov 2026 | Require an in-app notification inbox; keep SMTP optional. | Guarantees demonstrable delivery without external email dependency. |
| 29 Nov 2026 | Defer OCR, auth, queues, RAG, vector databases, microservices, and external verification APIs. | Protects the deployed P0 path and one-day schedule. |
| 30 Nov 2026 | Show missing uploads separately from uploaded-but-misclassified PDFs in the final report. | Prevents an empty slot from being described as the wrong document type and keeps technical codes in audit details. |
| 30 Nov 2026 | Use local Tesseract OCR only for PDF pages that contain images but no text layer. | Keeps sensitive document images local, preserves the existing text-PDF path, and makes unavailable/low-confidence OCR a pending result. Direct image uploads remain out of scope. |
| 30 Nov 2026 | Require `APP_ACCESS_PASSWORD` in public deployment instructions while leaving it optional for local development. | Adds a minimal shared-password barrier before backend access without altering the workflow; it is explicitly not a substitute for production identity and access management. |

## Update checklist

When updating this file:

1. Change the current phase and overall status.
2. Mark only verified acceptance criteria complete.
3. Record the exact test command and result.
4. Add new blockers immediately and remove or resolve stale ones.
5. Record material architecture or scope decisions.
6. Set the next concrete task.
