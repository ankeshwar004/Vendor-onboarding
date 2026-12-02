# VendorGuard AI V2 — Incremental Implementation Plan

## 1. Purpose and planning basis

This plan upgrades the existing VendorGuard AI V1 modular monolith incrementally toward the proposed V2 architecture. It is based on a repository-wide inspection of the workflow, services, Pydantic contracts, PostgreSQL schema and repository, policy/configuration, tests, scripts, and Streamlit UI.

The requested `docs/architecture.md` was not present during inspection. The source architecture was the untracked root-level `ARCHITECTURE.md`. Before implementation begins, move or copy that document to `docs/architecture.md` in a dedicated documentation change so the canonical path is unambiguous; do not silently delete the root file while it may contain uncommitted user work.

Current baseline verification on 2 December 2026:

- Command: `.\.venv-vendor\Scripts\python.exe -m pytest -q -rs`
- Result: **92 passed, 16 skipped**.
- Skips: PostgreSQL tests without `TEST_DATABASE_URL`/workflow database configuration and opt-in live OpenRouter tests.
- Working tree observed before this plan: untracked `ARCHITECTURE.md` and `tests/fixtures/documents/pan.pdf`. Both must be preserved.

This document is a plan only. No application code, schema, configuration, or tests were changed as part of this inspection.

## 2. Existing architecture and reusable baseline

### Runtime flow

The current LangGraph flow is:

`initialize → validate → extract (when usable documents exist) → verify → screen → decide → approved|pending|rejected → END`

`src/workflow/graph.py` owns routing and a generic audit wrapper. `src/workflow/nodes.py` keeps nodes reasonably thin and delegates domain behavior to services. Runtime PDF bytes are passed through `UploadContext`; graph state is Pydantic-based but contains submission data and transient extraction results. The graph has no durable checkpointer or interrupt/resume path.

### Components to preserve and extend

| Existing component | Reuse strategy |
|---|---|
| `src/services/validation.py` | Preserve normalization, Indian PAN/GSTIN/IFSC/account validation, issue collection, and stable codes. Extend contracts rather than duplicating validators. |
| `src/services/document.py` | Retain PDF limits, native text extraction, local OCR fallback, and controlled failure codes. Refactor behind preprocessing/extractor interfaces only when Phase 2 requires it. |
| `src/services/extraction.py` | Preserve `DocumentExtractor` as a compatibility facade, strict OpenRouter structured output, bounded retries, disabled sensitive tracing, and excerpt grounding. Add adapters behind the facade. |
| `src/services/verification.py` | Reuse deterministic comparisons and name matching. Evolve outputs to revision-, dependency-, and evidence-aware check records. |
| `src/services/screening.py` | Preserve exact identifier blocklist rejection, fuzzy-name review, duplicate checks, and HMAC account matching. Add revision/policy metadata without weakening precedence. |
| `src/services/decision.py` | Retain deterministic precedence: exact configured blocking rule first; otherwise unresolved/unknown issues imply `PENDING`; approval requires all mandatory checks. The LLM must never call or override this policy. |
| `src/database/repository.py` | Keep parameterized psycopg 3 access and transaction ownership. Split into focused repositories only when growth makes it necessary, with `VendorRepository` retained as a compatibility facade. |
| `src/database/schema.sql` | Keep as the clean-install schema. Introduce ordered additive migrations for deployed databases; never drop/replace V1 tables destructively. |
| `src/models/schemas.py`, `state.py` | Preserve existing enums and V1 contracts. Add V2 lifecycle/evidence/issue contracts in separate modules or backward-compatible fields. |
| `src/ui/*`, `app.py` | Preserve the current submission, report, dashboard, and inbox happy paths. Add application status, correction, and reviewer views incrementally through application services. |
| Existing tests/fixtures | Freeze as V1 regression coverage. Continue mocked-provider CI tests, opt-in synthetic live tests, PostgreSQL integration tests, and sensitive-data assertions. |

### Current strengths

- Final decisions, screening, validation, and matching are deterministic.
- Extraction is limited to classification/structured extraction and is checked against page text.
- Provider and OCR failures produce unresolved evidence rather than successful results.
- Sensitive account matching uses an HMAC fingerprint; reports persist masked values and redacted excerpts.
- Finalization is transaction-scoped through the pooled connection context, and the existing tests cover rollback behavior.
- The five required V1 scenarios already have unit/workflow/UI coverage.
- Policy thresholds and the OpenRouter model are configuration-driven.

## 3. Gap analysis against V2

| V2 capability | Current state | Required increment |
|---|---|---|
| Durable application lifecycle | Each submission creates a new run/submission; no stable application/revision identity | Add applications and immutable revisions, preserving V1 submission/run links and history. |
| Operational status separate from decision | `RunStatus` only has running/completed/failed; `PENDING` is stored as a completed decision | Add execution statuses such as processing, waiting vendor/reviewer, retryable error, and closed without changing the decision enum. |
| Durable document assets and versions | Optional `storage_path`; bytes live only in Streamlit `UploadContext` | Add a storage abstraction, immutable assets/document versions, active versioning, and metadata validation. Do not checkpoint bytes. |
| Multimodal routing | Native PDF text with page-level OCR fallback; no vision | Add page analysis, extraction routing, configurable vision escalation, page/crop budgets, and typed provider failures. |
| Candidate evidence and fusion | One accepted value per field; ungrounded values are discarded | Persist competing candidates and provenance, then deterministically resolve to verified/conflict/missing/low-confidence states. Preserve rejected candidates for audit. |
| Revision-aware checks | Checks belong only to a run | Add application/revision, dependency keys/hash, evidence references, checked policy version, and stale/invalidated semantics. |
| Durable LangGraph resume | No checkpointer, interrupt, or thread ID | Add PostgreSQL checkpointing with stable application `thread_id`, side-effect-free interrupt, validated `Command(resume=...)`, and reconciliation. |
| Actionable issues and feedback | Corrective actions are strings in a decision/notification | Add issue lifecycle, actor ownership, structured feedback, expected revision, attempt limits, and idempotency keys. |
| Selective re-verification | Every run executes the whole flow | Add dependency registry and invalidation so changed documents/fields rerun only affected extraction/checks plus decision. |
| Reviewer authorization | Shared optional app password; no roles or ownership | Add an authorization boundary and reviewer actions before exposing resolution controls. Do not describe the current password as production identity. |
| Scoped conversational help | No chatbot | Add only after authoritative status/issues and authorized command services exist. Chat may explain persisted codes and initiate validated tools, never mutate sensitive fields or decide. |
| Outbox/idempotent side effects | Unique notification per run/channel; event sequence conflict handling | Add deduplication keys and an outbox transaction boundary. Keep delivery synchronous initially because workers are excluded. |
| Observability | Safe logging and basic audit events; no durations/model/prompt/retry metadata | Add redacted structured stage metrics and transition events without raw identifiers, document text, prompts, or model output. |

## 4. Architectural conflicts and decisions required

1. **Roadmap versus current exclusions.** `ARCHITECTURE.md` proposes evaluation/benchmarking, optional FastAPI/workers, external verification, and production extensions. They are explicitly excluded from this implementation. Phase 6 below is a release-hardening phase, not an AI evaluation framework. FastAPI, Redis/Celery, external government/bank APIs, RAG/vector storage, and microservices remain deferred.

2. **Architecture path and repository status.** The architecture file is at root and untracked, while the request names `docs/architecture.md`. Resolve this as a documentation-only prerequisite without overwriting user work.

3. **Phase ordering.** The proposed architecture places multimodal work before durable state. Full persisted evidence requires stable document/version IDs, so the plan first establishes additive lifecycle/storage/evidence foundations, then adds multimodal adapters, and only afterward changes orchestration. This limits parallel persistence models and rework.

4. **Repository layout versus AGENTS.md.** The architecture's conceptual `src/application/`, `src/agents/`, and service subpackages must not become alternate package trees prematurely. Keep Streamlit in `app.py`/`src/ui`, orchestration in `src/workflow`, business logic in `src/services`, contracts in `src/models`, and persistence in `src/database`. Add small modules only as responsibilities become real. Avoid a module/package name collision such as both `services/extraction.py` and `services/extraction/`.

5. **Source of truth.** PostgreSQL business tables remain authoritative. LangGraph checkpoints are execution snapshots, not the source of decisions, permissions, issues, or evidence. A resume must validate the persisted event/revision before invoking the graph.

6. **Sensitive raw values.** V2 evidence fusion needs exact comparisons but V1 stores only masked extracted values. Persist exact candidate values only when necessary, encrypted with a separately managed key; retain keyed fingerprints for equality lookup and masked previews for UI. Do not put raw values in checkpoints, audit JSON, chat history, or logs. Key rotation needs versioned encryption/fingerprint metadata.

7. **Notification outbox without workers.** The outbox is still useful for atomic deduplication, but background workers are excluded. Deliver synchronously after commit or during a safe UI-triggered drain, with retry state visible; never hold the finalization transaction open during provider delivery.

8. **Vision semantics.** Vision may interpret selected images and return candidates, but cannot authenticate a document. Visual anomalies are review signals only. Critical visual-only evidence remains pending unless deterministically corroborated.

9. **Current graph debug block.** The `if __name__ == "__main__"` block in `src/workflow/graph.py` calls `build_graph()` without required arguments and uses invalid path construction. It is outside runtime imports but is a maintenance defect; address it in the baseline hardening phase without changing workflow behavior.

10. **Existing live-provider blocker.** `PROGRESS.md` records unresolved OpenRouter strict-schema/provider compatibility. Before vision is enabled, select configured text/vision models based on verified capabilities; never silently substitute fake or heuristic success.

## 5. Incremental implementation phases

Each phase is a separate implementation task. Do not begin a later phase until the preceding gate passes. After every phase, update `PROGRESS.md` with exact commands/results and update README/config examples for behavior or setup changes.

### Phase 0 — Baseline freeze and migration framework

**Goal:** establish a verified V1 compatibility baseline and a safe way to evolve PostgreSQL.

**Work**

- Canonicalize the architecture document path while preserving the untracked source.
- Add a migration runner and ordered, transactional SQL migrations with a migration-history table/advisory lock; make repeated execution safe.
- Define the policy for clean installs: `schema.sql` represents the current full schema, while migrations upgrade existing deployments. Test both paths converge.
- Add characterization tests for decision precedence, graph stage order, transaction rollback, event/notification idempotency, and sensitive-data redaction.
- Remove or repair the broken graph debug entry point without altering runtime behavior.
- Record current OpenRouter capability limitations and configuration assumptions.

**Affected files**

- `docs/architecture.md`, `docs/adr/*` (only small decisions that need permanence)
- `src/database/schema.sql`, new `src/database/migrations/*.sql`, `src/database/repository.py`
- new `scripts/migrate_db.py`; retain `scripts/init_db.py` compatibility
- `src/workflow/graph.py`
- `tests/test_database.py`, `tests/test_workflow.py`, `tests/test_decision.py`
- `README.md`, `.env.example` if present, `PROGRESS.md`

**Completion gate**

- Existing 92 non-live tests still pass.
- Clean install and V1-to-current migration pass against PostgreSQL and produce equivalent schemas.
- Applying migrations twice is a no-op; failed migration rolls back.
- Five V1 scenarios and redaction assertions pass unchanged.

### Phase 1 — Application, revision, document-version, and evidence foundations

**Goal:** introduce V2 identities and persistence without changing the visible V1 workflow.

**Work**

- Add lifecycle enums/models for application, revision, execution status, document asset/version, extraction run, field candidate/resolution, and revision-aware check metadata.
- Add additive tables/columns and foreign keys. Backfill/link V1 submissions and runs where practical; never rewrite or delete audit history.
- Introduce a `DocumentStorage` protocol with a safe local development adapter and configurable private-object-storage adapter boundary. Store immutable references and hashes, not bytes in state.
- Add focused repository methods for applications, revisions, document versions, and evidence. Keep current `VendorRepository` methods working.
- On new V1 submission, create/link application revision 1 behind the existing UI path while retaining existing submission/run records.
- Add optimistic revision checks and idempotency keys to mutation services.

**Affected files**

- `src/models/schemas.py`, `src/models/state.py`, new focused model modules if needed
- `src/settings.py`, `config/policy.yml`
- `src/database/schema.sql`, `src/database/migrations/*`, `src/database/repository.py`
- new `src/services/storage.py` and `src/services/application.py` (or equivalently scoped modules)
- `src/workflow/nodes.py`, `src/ui/submit.py`
- `tests/test_database.py`, `tests/test_workflow.py`, new storage/application unit tests
- `README.md`, `PROGRESS.md`

**Completion gate**

- Current UI and graph outcomes are unchanged.
- Assets and document versions are immutable, revisions are monotonic, duplicate commands are idempotent, and stale expected revisions fail safely.
- A submitted application can be reconstructed from PostgreSQL/storage references without Streamlit session bytes.
- Raw document bytes and sensitive exact values do not appear in run events, logs, or checkpoints.

### Phase 2 — Multimodal extraction and deterministic evidence fusion

**Goal:** route native text, OCR, and optionally vision into a common evidence model while preserving the existing extractor facade.

**Work**

- Define `ExtractionRequest`, `FieldCandidate`, and `ExtractionResult` contracts plus extractor protocols.
- Extend preprocessing to record page text/quality, render selected pages, and preserve transform/provenance metadata under configured size/page/pixel/DPI budgets.
- Implement native-text and OCR adapters by reusing current PDF/OCR code.
- Implement a configurable OpenRouter vision adapter using only selected pages/crops, a separate configured model, bounded attempts/timeouts, and strict typed output. Disabled/unavailable vision yields unresolved evidence, never fake success.
- Add a deterministic router: native text first, OCR for image pages, vision only for configured low-confidence/missing/complex cases.
- Persist all grounded candidates and warnings. Implement fusion statuses (`VERIFIED`, `CONFLICT`, `MISSING`, `LOW_CONFIDENCE`, `INVALID_FORMAT`, `UNVERIFIED`) and deterministic candidate selection/rationale.
- Keep `DocumentExtractor.extract_document(...)` as a compatibility facade returning the V1 shape until downstream workflow migration completes.
- Ensure document text/image instructions are treated as untrusted content and expected form values are not included in first-pass extraction.

**Affected files**

- `src/models/schemas.py` and new evidence contracts
- `src/services/document.py`, `src/services/extraction.py`; add narrowly named adapter/router/fusion modules without module/package collisions
- `src/prompts/document_extract.txt`, new versioned vision prompt
- `src/settings.py`, `config/policy.yml`
- `src/database/repository.py`, migrations for extraction/evidence metadata
- `tests/test_extraction.py`, new fusion/routing tests and synthetic rotated/blurred/conflicting fixtures
- `README.md`, `PROGRESS.md`

**Completion gate**

- Native and scanned V1 fixtures retain their results.
- Routing, cost/page caps, provider outage, low confidence, prompt injection, OCR/vision agreement, and OCR/vision conflict are covered.
- Conflicts are persisted and cause pending review; no majority vote or model confidence can bypass exact critical-field rules.
- Live OpenRouter tests remain opt-in and synthetic; CI uses real adapter contracts with mocked external boundaries only.

### Phase 3 — Revision-aware verification, dependencies, and deterministic decisions

**Goal:** make checks traceable to evidence and safe for selective recomputation.

**Work**

- Extend `CheckResult` with dependency keys/hash, evidence IDs, revision, policy version, reason code, and checked timestamp while preserving current display fields.
- Build a deterministic dependency registry from claims/documents/evidence to checks.
- Adapt verification and screening to field resolutions rather than direct LLM values; retain current normalization, matching, HMAC, and blocklist logic.
- Pin each decision to a consistent application revision and policy version.
- Add finalization guards for latest revision, mandatory unresolved checks/issues, uniqueness, and screening freshness.
- Move policy-defined mandatory checks, retry/expiry limits, model routing, and thresholds into validated settings/policy without hardcoded success.
- Preserve exact hard-block override, then pending/unknown precedence, then approval only when all required checks pass.

**Affected files**

- `src/models/schemas.py`, `src/models/state.py`
- `src/services/verification.py`, `screening.py`, `decision.py`, `validation.py`
- new `src/workflow/dependencies.py`
- `src/settings.py`, `config/policy.yml`
- `src/database/repository.py`, migrations
- `src/ui/report.py`
- `tests/test_decision.py`, `test_database.py`, `test_workflow.py`
- `README.md`, `PROGRESS.md`

**Completion gate**

- Every persisted decision identifies revision, policy, checks, and evidence references.
- Changed bank evidence invalidates bank/name/account/duplicate dependencies but not unchanged PAN/GST extraction.
- Expired/stale/unknown mandatory checks cannot approve.
- Five V1 scenarios and new conflict/provider-outage scenarios pass.

### Phase 4 — Durable LangGraph execution, issues, and resume

**Goal:** make pending work resumable across process restarts with idempotent side effects.

**Work**

- Reduce graph state to IDs/references and routing metadata; remove raw form/document content and PDF bytes from checkpoint state.
- Configure a PostgreSQL LangGraph checkpointer in a separate schema and stable application UUID `thread_id`.
- Split workflow into preprocess/route/extract/fuse/verify/screen/decide/finalize and pending issue-planning/persistence/wait/apply-feedback/invalidation paths. Keep nodes thin.
- Add deterministic issue planning and issue lifecycle persistence with vendor/reviewer/system ownership.
- Implement a dedicated side-effect-free `interrupt()` wait node.
- Persist and authorize feedback before `Command(resume=...)`; validate actor, issue, idempotency key, expected revision, event ID, and allowed action.
- Add bounded retry/retryable-error handling and reconciliation for a crash between feedback commit and graph resume.
- Add outbox records atomically with final decision; drain synchronously/idempotently until background processing is explicitly in scope.

**Affected files**

- `src/models/state.py`, issue/feedback contracts
- `src/workflow/graph.py`, `nodes.py`, new `checkpoint.py`, `dependencies.py`
- new `src/services/resolution.py`; update `notification.py`, `application.py`
- `src/database/connection.py`, `repository.py`, `schema.sql`, migrations
- `src/settings.py`, `config/policy.yml`
- `tests/test_workflow.py`, `test_database.py`, new resume/replay tests
- `README.md`, `PROGRESS.md`

**Completion gate**

- A pending bank mismatch survives process restart and resumes after replacement evidence without original UI bytes.
- Stale, unauthorized, malformed, or replayed feedback cannot mutate state or duplicate events/notifications/vendors.
- Restart during interrupt and crash-window reconciliation tests pass against PostgreSQL.
- Technical failures never produce `APPROVED` or `REJECTED` unless an independently persisted exact hard-block rule applies.

### Phase 5 — Streamlit vendor correction and reviewer workflow

**Goal:** expose durable issues and authorized resolution through the existing Streamlit application.

**Work**

- Add application-scoped status and issue views with masked evidence and clear ownership/action.
- Add secure structured correction forms and replacement uploads; never collect sensitive changes in free-text chat.
- Add a reviewer queue and evidence view with explicit permitted resolution actions and required rationale.
- Add an authorization service boundary for ownership/roles and tenant-ready repository filters. If production-grade identity is unavailable, keep the feature restricted to synthetic/demo use and state that limitation clearly.
- Preserve existing run dashboard, report, inbox, and new-submission paths.
- Provide audit history for revisions, superseded issues, feedback, and decisions.

**Affected files**

- `app.py`, `src/ui/submit.py`, `dashboard.py`, `report.py`; new focused vendor/reviewer UI modules
- `src/services/application.py`, `resolution.py`, authorization module
- `src/database/repository.py`
- `tests/test_ui.py`, `test_workflow.py`, authorization tests
- `README.md`, `PROGRESS.md`

**Completion gate**

- Vendor correction and reviewer resolution work end-to-end using persisted application/issue state.
- Unauthorized cross-application/reviewer actions fail and are audited safely.
- UI never displays full PAN/GSTIN/account numbers, raw documents, or unredacted model content.
- Existing V1 Streamlit happy path and inbox regression tests pass.

### Phase 6 — Scoped conversational assistant and release hardening

**Goal:** add optional explanation/coordination without granting decision authority, then harden the V2 release.

**Work**

- Add an application-scoped assistant that can only call allow-listed, server-authorized tools: status, pending issues, stored decision explanation, secure upload/form actions, re-verification request, and permitted escalation.
- Generate explanations from persisted reason codes/templates; any LLM wording is non-authoritative and cannot create decisions, resolve issues, execute SQL/HTTP, or directly mutate sensitive values.
- Store redacted, application-scoped conversation records with retention controls; do not send full identifiers, account data, raw documents, or unrestricted history to the model.
- Add structured redacted metrics for stage duration, adapter/model/prompt version, retries, issue/decision transitions, and outbox attempts.
- Run full unit/integration/UI/regression suites and opt-in synthetic live smoke tests. Update operations, migration, rollback, privacy, and limitation documentation.
- Do **not** add an AI evaluation/benchmark framework, DeepEval, FastAPI, workers, external verification APIs, RAG/vector storage, Redis/Celery, React, or microservices.

**Affected files**

- new narrowly scoped assistant/tool modules under existing service/UI boundaries
- `src/ui/*`, `src/services/notification.py`, authorization/application services
- `src/models/*`, `src/database/*`, migrations
- `src/settings.py`, `config/policy.yml`
- normal unit/integration/security/regression tests
- `README.md`, `PROGRESS.md`, operational docs

**Completion gate**

- Tool authorization, prompt injection, invented-status, direct-approval, replay, and data-leak tests pass.
- Assistant wording cannot change deterministic outcomes and always reflects persisted state.
- Full suite passes with PostgreSQL integration enabled; opt-in live synthetic smoke results are recorded separately.
- Migration and rollback procedures are documented and verified on a V1 database copy before release.

## 6. Cross-phase testing strategy

### Tests retained in every phase

- V1 happy path, legitimate legal-name abbreviation, wrong document type, inconsistent bank ownership, and exact verified blocklist match.
- Validation/normalization boundaries, evidence grounding, similarity threshold edges, decision precedence, duplicate/shared-account screening, and sensitive-data leakage checks.
- External boundaries mocked in CI; no production/demo path may silently substitute a fake success.
- Live OpenRouter tests remain explicit opt-in tests using synthetic documents.

### New PostgreSQL integration coverage

- Migration ordering, repeatability, rollback, clean-install parity, and V1 data preservation.
- Application revision monotonicity and optimistic concurrency.
- Document version immutability and active-version uniqueness.
- Candidate/evidence lineage, check dependency uniqueness, issue/event ordering, and decision-to-revision consistency.
- Checkpointer restart/resume, duplicate feedback, stale feedback, crash reconciliation, outbox deduplication, and finalization transaction guards.

### Security and privacy regression coverage

- Raw document text, prompts, full PAN/GSTIN/account numbers, secrets, storage URLs, and exact evidence values absent from logs, exceptions, events, notifications, UI tables, checkpoints, and chat metadata.
- Malicious instructions embedded in PDFs/chat do not alter routing, policy, tool authorization, or decisions.
- Provider timeout/unavailability, malformed output, and OCR/vision conflict resolve to controlled pending/retryable states.
- Authorization tests cover ownership, reviewer assignment/role, expected revision, and tenant-ready filtering.

## 7. Primary regression risks and mitigations

| Risk | Mitigation |
|---|---|
| V2 schema breaks V1 reports/runs | Add only additive migrations initially; preserve V1 foreign keys and repository methods; test reports on pre-migration rows. |
| Checkpoint state leaks sensitive data | Store only IDs and routing metadata; add serialized-checkpoint leakage tests. |
| Candidate fusion weakens exact-match rules | Keep fusion deterministic and field-specific; exact critical conflicts remain unresolved; decision service consumes resolved statuses only. |
| Vision increases cost or creates false confidence | Default off, configured model/page/attempt budgets, conditional routing, persisted provenance, no authentication claims. |
| Replay duplicates approval or notifications | Unique idempotency/dedup keys, revision guard, atomic finalization/outbox, replay integration tests. |
| Selective reprocessing reuses stale checks | Dependency hash includes revision/evidence/policy/extractor inputs; screening has freshness rules; default to recompute/pending when uncertain. |
| Module refactor breaks imports | Retain facades and existing import paths; avoid simultaneous module/package names; migrate callers only after compatibility tests. |
| HMAC/encryption key changes break matching/decryption | Version keys/fingerprints, document rotation procedure, never casually replace `APP_HMAC_SECRET`. |
| Shared-password UI is mistaken for production authorization | Gate reviewer/correction capabilities behind an authorization service; label demo-only deployments; do not claim production readiness without identity controls. |
| Provider capability mismatch blocks extraction | Validate configured model capabilities in opt-in smoke tests; typed unavailable result; no fallback that manufactures success. |

## 8. Deferred work

The following are intentionally outside this plan unless separately requested: AI evaluation/benchmarking frameworks and DeepEval, external government or banking verification, policy RAG/vector databases, FastAPI, React, Redis/Celery/background workers, microservices, and automatic policy exceptions. The architecture should leave clean interfaces for future work but must not build speculative infrastructure for it now.

## 9. Recommended first implementation task

Begin with **Phase 0 only**. It creates the migration and regression safety net needed for every later database/workflow change and resolves the architecture-document path discrepancy. Do not start multimodal, checkpoint, HITL, reviewer, or chat implementation in the same change.
