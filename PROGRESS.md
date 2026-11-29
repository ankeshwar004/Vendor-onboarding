# VendorGuard AI — Progress Tracker

Last updated: 29 November 2026 (Asia/Calcutta)

## Current status

- Overall state: Phase 4 backend implemented. Live OpenRouter acceptance is pending configuration.
- Current phase: Phase 4. Streamlit work has not started.
- Latest completed work: Compiled the typed workflow with conditional routing, reusable extraction, PostgreSQL audit and report persistence, vendor registration, and the in-app inbox.
- Next task: Run the synthetic backend happy path with a configured OpenRouter key and model.

## Phase tracking

| Phase | Scope | Status | Evidence / next action |
|---|---|---|---|
| Planning | Requirements, architecture, rules, phased plan | Complete | `PLAN.md` created and repository structure confirmed. |
| 0 | Confirm rubric and freeze scope | Blocked | `CASE_STUDY.pdf` is not currently present; add and review it. |
| 1 | Project skeleton, configuration, database | Complete | PostgreSQL connectivity, isolated schema initialization, and repository round trip verified. |
| 2 | Deterministic domain core | Complete | Unit tests cover identifier formats, decision precedence, and missing evidence. |
| 3 | PDF and LLM extraction vertical slice | Blocked | Implemented and tested with mocked HTTP. Live acceptance requires OpenRouter credentials and a structured-output-capable model. |
| 4 | Happy-path LangGraph and persistence | Blocked | Verified routing, approval, audit, report, notification, and rollback against PostgreSQL with mocked model output. Live-provider acceptance requires OpenRouter configuration. |
| 5 | Streamlit demonstration UI | Not started | Build on the persisted happy path. |
| 6 | Required edge cases and scenario tests | Not started | Generate synthetic fixtures after happy path passes. |
| 7 | Deployment and reliability pass | Not started | Provision managed PostgreSQL and Streamlit deployment. |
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

## Remaining P0 tasks

- [ ] Review `CASE_STUDY.pdf` and map every rubric/submission requirement.
- [ ] Run the opt-in live OpenRouter smoke test on the synthetic GST certificate.
- [ ] Run the live-provider LangGraph happy path with all three synthetic PDFs.
- [ ] Build Streamlit submission, live progress, report, dashboard, and inbox views.
- [ ] Generate synthetic PDFs and pass all five required scenarios.
- [ ] Deploy, perform reliability/privacy checks, and finish submission documentation.

## Test results

| Date/time | Command | Result | Notes |
|---|---|---|---|
| 29 Nov 2026 | `python -m pytest -q` | 4 passed, 1 skipped | Configuration, extraction contract, and masking checks passed. PostgreSQL round-trip skipped because `TEST_DATABASE_URL` was unavailable. |
| 29 Nov 2026 | `$env:PYTHONPATH = (Resolve-Path .venv/phase2-deps).Path` then `python -m pytest -q` | 22 passed, 1 skipped | Phase 2 unit tests passed. PostgreSQL round-trip remains skipped without `TEST_DATABASE_URL`. |
| 29 Nov 2026 | State smoke check and `python -m pytest -q` with the same dependency path | 22 passed, 1 skipped | Verified field descriptions, defaults, collection isolation, and UUID parsing after switching state to Pydantic. |
| 29 Nov 2026 | `python -m scripts.generate_fixtures` and `python -m pytest -q tests/test_extraction.py` with the same dependency path | 22 passed, 1 skipped | Generated GST, PAN, bank, and no-text PDFs. Mocked extraction tests passed. |
| 29 Nov 2026 | `python -m pytest -q -rs` with the same dependency path | 44 passed, 2 skipped | Live OpenRouter smoke and PostgreSQL integration tests skipped. |
| 29 Nov 2026 | `python -m pytest -q -rs` after the LangChain extraction refactor | 48 passed, 2 skipped | Mocked transport verified strict schema, refusal and truncation handling, and retries. An injected Runnable test verified reuse. Live OpenRouter and PostgreSQL remain pending. |
| 29 Nov 2026 | `python -m pytest -q tests/test_database.py` with the configured URL supplied as `TEST_DATABASE_URL` | 5 passed | The isolated PostgreSQL repository round trip passed. |
| 29 Nov 2026 | `python -m pytest -q -rs` with `RUN_CONFIGURED_WORKFLOW_DB=1` and local dependency path | 53 passed, 3 skipped | Five workflow scenarios passed against PostgreSQL in an isolated schema. The suite skipped the separately verified repository round trip and both live OpenRouter tests. |
| 29 Nov 2026 | `python -m pytest -q -rs` with the configured URL supplied as `TEST_DATABASE_URL` | 54 passed, 2 skipped | The `VendorRepository` refactor passed the PostgreSQL round trip and all five workflow scenarios, including finalization rollback. The live OpenRouter tests were skipped. |

## Blockers and risks

| Item | State | Impact | Resolution |
|---|---|---|---|
| Candidate guide unavailable | Blocking Phase 0 | Exact PS-2 rubric and submission requirements cannot be verified. | Add `CASE_STUDY.pdf`, then update the rubric checklist and plan if needed. |
| OpenRouter configuration unavailable | Blocking live acceptance for Phases 3–4 | Live extraction and the real-provider workflow happy path remain unverified. | Set `OPENROUTER_API_KEY` and `OPENROUTER_MODEL`, then run the documented opt-in tests. |

## Decisions and scope changes

| Date | Decision | Reason |
|---|---|---|
| 29 Nov 2026 | Use the user-specified compact `src/` structure. | Keeps the one-day MVP easy to navigate and implement. |
| 29 Nov 2026 | Use deterministic final decisions; restrict the LLM to classification/extraction. | Reliability, explainability, and policy control. |
| 29 Nov 2026 | Require an in-app notification inbox; keep SMTP optional. | Guarantees demonstrable delivery without external email dependency. |
| 29 Nov 2026 | Defer OCR, auth, queues, RAG, vector databases, microservices, and external verification APIs. | Protects the deployed P0 path and one-day schedule. |

## Update checklist

When updating this file:

1. Change the current phase and overall status.
2. Mark only verified acceptance criteria complete.
3. Record the exact test command and result.
4. Add new blockers immediately and remove or resolve stale ones.
5. Record material architecture or scope decisions.
6. Set the next concrete task.
