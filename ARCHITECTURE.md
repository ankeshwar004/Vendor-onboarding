# VendorGuard AI V2 — System Architecture

> Status: proposed design for incremental implementation. Existing baseline: VendorGuard AI repository (`main`), README and `src/workflow/graph.py` reviewed on 2026-12-02. This document specifies target architecture, not implemented functionality.

## 1. Goals and scope

Transform the existing PDF-based onboarding pipeline into a resumable, evidence-grounded multimodal onboarding platform. Extract PAN, GST and bank-proof fields; verify against submitted data; screen duplicates and internal blocklists; explain decisions; resolve missing or inconsistent evidence through vendor interaction or authorized human review.

**Design principles:** deterministic decisions, LLMs for interpretation not authorization, field-level provenance, least privilege, bounded retries, idempotent side effects, incremental migration, low-cost defaults.

**Non-goals:** legal certification of documents, autonomous approval overrides, training a foundation model, automatic external verification without authorized providers. Visual anomalies are review signals, not proof of fraud. PAN/GST/IFSC format validation does not establish official issuance or ownership.

## 2. Current architecture (V1)

Existing stack: Python, Streamlit, LangGraph, Pydantic, PostgreSQL/Neon, PyMuPDF, Tesseract, OpenRouter structured outputs, YAML policy. The current graph runs `initialize → validate → extract → verify → screen → decide → approved/pending/rejected → END`. Validation can skip extraction when there are no usable documents. Each node writes audit events; the final decision, approved vendor record and notification are committed together. `graph.compile()` currently has no checkpointer; PDFs are supplied through runtime `UploadContext`. Existing extraction checks text excerpts against cited pages, and low-confidence OCR requires review. Preserve these safeguards.

## 3. High-level design (HLD)

```mermaid
flowchart TD
    V[Vendor portal and chat] --> API[Application service / API]
    R[Reviewer console] --> API
    API --> G[LangGraph workflow orchestrator]
    API --> DB[(PostgreSQL)]
    G --> I[Ingestion and document preprocessing]
    I --> X[Extraction router]
    X --> N[Native PDF text + structured text LLM]
    X --> O[OCR + structured text LLM]
    X --> M[Vision LLM]
    N --> F[Evidence fusion and conflict detection]
    O --> F
    M --> F
    F --> Q[Verification and screening]
    Q --> E[Optional authorized external verification]
    E --> D[Deterministic policy engine]
    D -->|Pass| A[Approved]
    D -->|Hard failure| J[Rejected]
    D -->|Unresolved| P[Pending issue planner]
    P --> H[Persist and interrupt]
    H --> C[Vendor clarification / reviewer task]
    C --> API
    API -->|Validated resume event| U[Selective reprocessing]
    U --> X
    U --> Q
    G <--> DB
    I <--> S[(Private document storage)]
    G --> T[Audit events and metrics]
```

### 3.1 Components and boundaries

| Component | Responsibility | Proposed implementation |
|---|---|---|
| Vendor portal | Submit, check status, chat, secure correction forms, uploads | Existing Streamlit initially |
| Reviewer console | Assign cases, inspect evidence, record authorized resolutions | Streamlit role-specific view |
| Application service | Authz, application lifecycle, uploads, idempotent commands | Python service layer; FastAPI optional |
| Workflow orchestrator | Conditional routing, checkpoints, resume, re-verification | LangGraph + PostgreSQL checkpointer |
| Document service | File validation, page rendering, text and quality analysis | PyMuPDF, Pillow/OpenCV where needed |
| Extraction service | Text/OCR/VLM adapters, typed output | Tesseract, OpenRouter adapters |
| Evidence fusion | Normalize, compare, score and preserve competing candidates | Pydantic + deterministic rules |
| Verification | Field, cross-document, form and external checks | Existing services + optional provider adapters |
| Decision service | Apply versioned policy and emit reasons | Existing YAML/rule engine |
| Resolution service | Plan issues, assign ownership, validate feedback | Typed state transitions |
| Chat assistant | Explain status and initiate approved tool calls | Tool-calling LLM with scoped tools |
| Persistence | Business state, evidence, checkpoints, outbox | Neon/PostgreSQL; separate checkpoint schema |
| Object storage | Durable encrypted originals/page assets | Private S3-compatible store; local adapter for development |
| Evaluation/monitoring | Quality, latency, cost, auditability | pytest, offline datasets, structured logs |

### 3.2 Deployment architecture

Start with a modular monolith, not microservices. Streamlit calls the application service directly; it is not the owner of business logic or workflow state. PostgreSQL is the business source of truth. Use private object storage so resumed runs do not depend on browser sessions or in-memory PDF bytes. Optional FastAPI and a worker can be added when separating UI and execution becomes useful. For a worker deployment, a PostgreSQL jobs table with leases and `FOR UPDATE SKIP LOCKED` is sufficient initially; Redis/Celery are not mandatory. All components use TLS and secrets from environment/secret manager. Public demonstrations use synthetic data only.

## 4. Workflow and state machine (LLD)

```mermaid
stateDiagram-v2
    [*] --> SUBMITTED
    SUBMITTED --> PROCESSING
    PROCESSING --> APPROVED: all required checks pass
    PROCESSING --> REJECTED: explicit hard-reject rule
    PROCESSING --> WAITING_VENDOR: correctable issue
    PROCESSING --> WAITING_REVIEWER: risk or ambiguity
    PROCESSING --> RETRYABLE_ERROR: infrastructure failure
    WAITING_VENDOR --> PROCESSING: validated feedback
    WAITING_REVIEWER --> PROCESSING: authorized resolution
    RETRYABLE_ERROR --> PROCESSING: bounded retry
    WAITING_VENDOR --> CLOSED: expiry or withdrawal
    WAITING_REVIEWER --> CLOSED: authorized closure
    APPROVED --> [*]
    REJECTED --> [*]
    CLOSED --> [*]
```

Keep business decision (`APPROVED`, `PENDING`, `REJECTED`) separate from operational execution status (`RUNNING`, `WAITING_VENDOR`, `WAITING_REVIEWER`, `FAILED`, `COMPLETED`). A provider outage must not produce a rejection or approval. Multiple open issues can exist; waiting status is a summary, not the sole source of task ownership.

### 4.1 Target LangGraph

```mermaid
flowchart TD
    START --> initialize
    initialize --> validate
    validate --> preprocess
    preprocess --> route_extraction
    route_extraction --> extract_text_ocr
    extract_text_ocr --> needs_vision{Vision needed?}
    needs_vision -->|Yes| extract_vision
    needs_vision -->|No| fuse_evidence
    extract_vision --> fuse_evidence
    fuse_evidence --> verify
    verify --> screen
    screen --> decide
    decide -->|approved/rejected| finalize
    finalize --> END
    decide -->|pending| plan_issues
    plan_issues --> persist_pending
    persist_pending --> wait_feedback
    wait_feedback --> apply_feedback
    apply_feedback --> invalidate_dependencies
    invalidate_dependencies -->|document changed| preprocess
    invalidate_dependencies -->|form changed or reviewed| verify
```

Implementation: use a stable application UUID as `thread_id`, durable PostgreSQL checkpointing, and `interrupt()` in a dedicated side-effect-free wait node. Resume with `Command(resume=...)` only after checking the actor, issue, application revision and event ID. Node replay is expected; side effects must be idempotent. Persist a feedback event before resume, and reconcile if the process crashes between committing the event and resuming the graph. Do not place raw document bytes in checkpoints; store immutable asset references. Avoid holding a database transaction open during LLM calls or while waiting for humans. Use separate audited transactions for stage start, result and finalization. Parallel extraction may be added across documents using LangGraph fan-out and keyed reducers; deduplicate by document/version/method.

```python
# Conceptual target interfaces; adapt to installed LangGraph version.
class OnboardingState(TypedDict, total=False):
    application_id: str
    revision: int
    policy_version: str
    document_refs: list[str]
    dirty_checks: list[str]
    evidence_ids: list[str]
    issue_ids: list[str]
    decision: str | None
    execution_status: str
    feedback_event_id: str | None
    retry_count: int

# Wait node is deliberately free of writes before interrupt.
def wait_feedback(state):
    event = interrupt({"application_id": state["application_id"],
                       "issue_ids": state["issue_ids"],
                       "revision": state["revision"]})
    return {"feedback_event_id": event["event_id"]}
```

Graph state should contain references and minimal routing metadata. Load sensitive fields through authorized repository methods. Configure checkpoint encryption/access/retention as appropriate. Disable raw prompt tracing and redact exception data, consistent with V1.

## 5. Multimodal document subsystem (LLD)

### 5.1 Ingestion and preprocessing

1. Validate magic bytes, MIME, size, page count and supported type. Keep PDF as default; optionally accept PNG/JPEG after validation. Reject malformed or encrypted files with clear resolution paths. Limit pixel dimensions and decompression resource usage.
2. Compute SHA-256, store immutable original and create document version. Scan files for malware in production.
3. Extract page text, spans and bounding boxes; measure usable text and rendering quality per page. Detect text-layer anomalies or mixed scanned/native pages.
4. Render selected pages at configurable DPI (e.g. 200–300); rotate/deskew and normalize contrast where needed. Preserve original image and transform metadata so evidence coordinates map back to original page.
5. Classify document type from content, not filename. Do not assume uploaded type is correct.

### 5.2 Extraction routing

| Condition | Action |
|---|---|
| Usable native text | Structured text extraction first |
| Scanned/image-only page | OCR then structured text extraction |
| Low OCR confidence, absent required fields, complex layout | Escalate selected page/crop to Vision LLM |
| OCR/vision disagreement or form mismatch | Preserve candidates; targeted retry or issue |
| High-risk document | Optionally OCR and vision in parallel |
| Provider unavailable / unreadable | Bounded retry, then unresolved evidence; pending |

Vision receives only relevant page images or crops, expected schema, and instructions to return observed values with page and region references. Treat document text/images as untrusted data: ignore embedded instructions. First-pass extraction should not receive user-supplied expected field values, to reduce confirmation bias. A vision model can help interpret layout and visually confusing characters; it does not authenticate a document. Do not use provider-supplied confidence as calibrated probability. Use providers approved for sensitive data with explicit retention/processing policies; otherwise run locally or only on synthetic fixtures.

### 5.3 Extraction interface and data contracts

```python
class ExtractionRequest(BaseModel):
    document_version_id: str
    expected_type: str
    page_ids: list[str]
    required_fields: list[str]
    policy_version: str

class FieldCandidate(BaseModel):
    field_name: str
    value: str | None
    source: Literal['native_text', 'ocr', 'vision']
    page: int                         # 1-based
    bbox: tuple[float, float, float, float] | None = None
    evidence_excerpt: str | None = None
    ocr_confidence: float | None = None
    model_id: str | None = None
    prompt_version: str | None = None

class ExtractionResult(BaseModel):
    document_version_id: str
    classified_type: str
    candidates: list[FieldCandidate]
    warnings: list[str]
    status: Literal['complete', 'partial', 'unavailable']

class Extractor(Protocol):
    def extract(self, request: ExtractionRequest) -> ExtractionResult: ...
```

Adapters: `NativeTextExtractor`, `OCRExtractor`, `VisionExtractor`; share a common schema, provider timeout and typed error handling. Use settings `ENABLE_VISION`, `VISION_MODEL`, `MAX_VISION_PAGES`, `MAX_PROVIDER_ATTEMPTS`, `OCR_MIN_CONFIDENCE`, `MAX_DOCUMENT_PAGES`. Keep existing `DocumentExtractor` facade for backwards compatibility. Text evidence must pass excerpt matching; visual evidence should reference an existing image/region and, where possible, be independently confirmed. Unverifiable visual-only critical fields remain pending unless an authorized independent verification resolves them.

### 5.4 Evidence fusion

Normalize identifiers (uppercase, allowed separators only), preserve leading zeros in account numbers, normalize names separately from exact identifier values. Never mutate the raw candidate. Deduplicate exact repeated candidates but preserve extraction lineage. Group by document version and field. Compare values; apply structural checks, grounded evidence checks, agreement and field-specific constraints. OCR+text LLM are not independent sources. Treat form values as claims, not corroborating evidence.

Suggested statuses: `VERIFIED`, `CONFLICT`, `MISSING`, `LOW_CONFIDENCE`, `INVALID_FORMAT`, `UNVERIFIED`. Use rule-based score/ranking initially; tune thresholds using labelled cases before interpreting scores probabilistically. No majority vote can override a hard policy conflict. Exact critical fields must match or be independently resolved; fuzzy name similarity is a review signal. Persist candidate IDs, chosen value reference, rationale and policy version. Never silently replace an older value after feedback.

## 6. Verification, screening and decision subsystem

### 6.1 Check contracts

```python
class CheckResult(BaseModel):
    check_code: str
    status: Literal['PASS', 'FAIL', 'UNKNOWN', 'NOT_APPLICABLE']
    severity: Literal['INFO', 'REVIEW', 'HARD_FAIL']
    dependency_keys: list[str]
    evidence_ids: list[str]
    reason_code: str
    checked_revision: int
    policy_version: str
```

| Check | Dependencies | Outcome policy |
|---|---|---|
| PAN format and form match | PAN claim + PAN document | Missing/mismatch → pending unless explicit hard rule |
| GSTIN format and embedded PAN | GSTIN + PAN claims/evidence | Mismatch → issue |
| Legal name consistency | PAN/GST/bank name evidence | Fuzzy mismatch → review |
| Bank account and IFSC | Bank proof + submitted fields | Exact mismatch → pending |
| Duplicate vendor | Canonical PAN/GST/account fingerprint | Existing policy; review ambiguity |
| Internal blocklist | PAN/GST/name, active list version | Exact active PAN/GST match → hard rejection per V1 |
| Document anomalies | Rendered document, metadata, extraction results | Review signal only |
| External verification | Authorized provider and field inputs | Unknown if unavailable; never fabricate success |

External adapters can include authorized GST/PAN verification and bank-account ownership checks; integrate only with legitimate providers, required consent, configured credentials and documented semantics. A public IFSC directory can validate branch information but cannot verify an account owner. Cache by normalized identifier fingerprint, provider and expiry; persist timestamp, reference and outcome. Rate limits/outage produce `UNKNOWN`. Make mandatory checks configurable by policy; do not silently treat skipped mandatory checks as passed.

### 6.2 Deterministic decision

```python
def decide(checks, policy):
    if policy.has_explicit_hard_reject(checks):
        return 'REJECTED'
    if policy.has_unresolved_required_checks(checks):
        return 'PENDING'
    if policy.all_required_checks_pass(checks):
        return 'APPROVED'
    return 'PENDING'
```

Evaluate on a consistent revision and pinned policy version. Finalization transaction checks latest application revision, absence of unresolved mandatory issues, uniqueness and current screening requirements; then writes decision, vendor record and outbox event atomically. Store machine-readable reason codes and evidence references. Recheck time-sensitive screening before approval. Reviewers can resolve permitted issues with evidence and rationale; cannot bypass hard-reject rules through the chatbot. Policy exceptions require a separately authorized process, if permitted at all.

## 7. Human-in-the-loop and chatbot (LLD)

### 7.1 Issue lifecycle

Each issue has `issue_id`, application/revision, check code, ownership (`VENDOR`, `REVIEWER`, `SYSTEM`), severity, required action, evidence references, status (`OPEN`, `SUBMITTED`, `RESOLVED`, `ESCALATED`, `SUPERSEDED`), attempts and timestamps. Generate issues deterministically from check outcomes; LLM only translates approved reason codes into understandable language. Group related issues to minimize rounds. Keep maximum clarification attempts and escalation configurable; expiry never silently approves.

```mermaid
sequenceDiagram
    participant G as Workflow
    participant DB as PostgreSQL
    participant C as Chat assistant
    participant V as Vendor
    G->>DB: Save pending issues and checkpoint
    G->>G: Interrupt
    V->>C: Why is my application pending?
    C->>DB: Read authorized issue summary
    C-->>V: Ask for corrected bank proof
    V->>C: Upload via secure form
    C->>DB: Validate and persist feedback event
    DB-->>G: Resume command referencing event ID
    G->>DB: Verify changed document and dependent checks
    G->>DB: Commit updated decision and notification
    C-->>V: Display persisted status
```

### 7.2 Chat tools

| Tool | Access and behavior |
|---|---|
| `get_application_status` | Read own application or assigned case |
| `get_pending_issues` | Read permitted issue summaries |
| `get_decision_explanation` | Explain stored reason codes, no invented checks |
| `request_document` | Return secure upload action for existing issue |
| `propose_field_update` | Return secure form; no direct sensitive mutation |
| `submit_new_document` | Register validated upload reference through application service |
| `request_reverification` | Enqueue validated feedback event; idempotent |
| `escalate_to_reviewer` | Create review task if policy allows |

Chat memory is application-scoped. Do not feed full bank numbers/PANs or raw documents to the conversational model. Separate conversation history from authoritative application data. All tool calls enforce actor identity, application ownership, role, issue status and expected revision on the server. No arbitrary SQL, HTTP tools or direct approve/reject actions. Model output never itself executes a state transition. Ask for sensitive corrections via authenticated structured form, not free-text chat. Reviewer console shows page evidence, competing candidates, check history, and permitted actions with audit reason.

### 7.3 Selective re-verification

Maintain dependency mapping from fields/documents to checks. On a replacement bank proof, invalidate bank extraction, account/name checks, duplicate fingerprint screening and affected aggregate decisions. Reuse PAN/GST extraction if unchanged; rerun any expired or policy-version-invalid checks. On a PAN claim change, invalidate dependent PAN/GST consistency, name and screening checks. Re-evaluate decision after every correction. Version all artifacts; mark stale issues superseded rather than deleting history.

Cache key example: `(document_sha256, extractor_version, model_id, prompt_version, preprocessing_version, policy_version)`. Do not reuse results across tenants without explicit authorization. Check result keys include dependency versions. Use optimistic concurrency with application revision and unique feedback event id; reject stale submissions or request refresh. On duplicate resume, return prior command result.

## 8. Database design

Extend existing tables via migrations; inspect actual V1 schema before naming or modifying tables. Logical target tables below are proposed, not a claim about existing schema.

```mermaid
erDiagram
    APPLICATION ||--o{ APPLICATION_REVISION : has
    APPLICATION ||--o{ DOCUMENT_VERSION : owns
    DOCUMENT_VERSION ||--o{ DOCUMENT_PAGE : contains
    DOCUMENT_VERSION ||--o{ EXTRACTION_RUN : processed_by
    EXTRACTION_RUN ||--o{ FIELD_EVIDENCE : yields
    APPLICATION_REVISION ||--o{ CHECK_RESULT : evaluated_by
    APPLICATION ||--o{ ISSUE : raises
    ISSUE ||--o{ FEEDBACK_EVENT : receives
    APPLICATION_REVISION ||--o{ DECISION : produces
    APPLICATION ||--o{ CHAT_MESSAGE : discusses
    APPLICATION ||--o{ AUDIT_EVENT : records
    APPLICATION ||--o{ OUTBOX_EVENT : emits
```

| Table | Key columns / constraints |
|---|---|
| applications | id PK, tenant_id, owner_id, current_revision, decision, execution_status, created_at, updated_at |
| application_revisions | application_id + revision unique, encrypted field payload, actor_id, created_at |
| document_versions | id PK, application_id FK, logical_type, version, object_key, sha256, mime, active, created_at; unique logical document/version |
| document_pages | id PK, document_version_id FK, page_number, render_key, quality_json; unique document/page |
| extraction_runs | id PK, document_version_id FK, method, cache_key, model_version, status, latency_ms, cost, created_at |
| field_evidence | id PK, extraction_run_id FK, field_name, encrypted value, masked preview, page_id, bbox, evidence_status, provenance_json |
| field_resolutions | revision, field_name, chosen_evidence_id nullable, status, reason_code, candidate_refs |
| check_results | id PK, application_id, revision, check_code, status, severity, dependency_hash, evidence_refs, policy_version, checked_at |
| issues | id PK, application_id, revision, check_code, owner_type, assignee, status, required_action, attempts |
| feedback_events | id PK, issue_id FK, actor_id, expected_revision, action, payload_ref, idempotency_key unique, processing_status |
| decisions | id PK, application_id, revision, policy_version, decision, reason_codes, created_at |
| chat_messages | id PK, application_id, actor_id, role, redacted_content, created_at |
| audit_events | id PK, application_id, revision, actor_id, event_type, stage, safe_payload, timestamp, idempotency_key unique |
| outbox_events | id PK, event_type, application_id, payload, delivery_status, attempts, next_attempt_at, dedup_key unique |
| workflow_jobs (optional) | id PK, application_id, command_ref, status, lease_until, attempt, idempotency_key unique |

Indexes: applications `(tenant_id, owner_id, updated_at)`; issues `(assignee, status)`; check results `(application_id, revision, check_code)`; evidence `(extraction_run_id, field_name)`; outbox `(delivery_status, next_attempt_at)`. Preserve unique vendor identities and account HMAC fingerprints per V1. Use authenticated encryption for sensitive values and keyed fingerprints for exact-match lookup. Do not expose raw identifiers through logs, audit JSON or chat. Checkpointer tables are managed independently by the installed LangGraph persistence library. Add retention/deletion policies for documents, checkpoints and chat; ensure deletion propagates to assets and backups according to policy.

## 9. Proposed API and application service

These endpoints are optional when using Streamlit-only deployment; implement equivalent typed application-service functions first.

| Method / path | Purpose |
|---|---|
| POST /v1/applications | Create draft/application |
| POST /v1/applications/{id}/documents | Register validated upload |
| POST /v1/applications/{id}/submit | Start workflow |
| GET /v1/applications/{id} | Status, masked summary and revision |
| GET /v1/applications/{id}/issues | Open issues |
| POST /v1/applications/{id}/feedback | Structured correction or new evidence |
| POST /v1/applications/{id}/chat | Scoped assistant interaction |
| GET /v1/applications/{id}/events | Paginated stage events / optional SSE |
| GET /v1/review/tasks | Authorized reviewer queue |
| POST /v1/review/tasks/{id}/resolution | Evidence-backed reviewer action |

Mutating operations accept idempotency key and expected revision. Return `202` for queued processing, `409` for stale revision, `403` for unauthorized actions, `422` for invalid input. Status responses never expose credentials or unmasked bank details. Derive actor identity from authentication, not request body.

Example feedback payload:

```json
{"issue_id":"issue-uuid","expected_revision":2,"action":"REPLACE_DOCUMENT","document_version_id":"doc-version-uuid","idempotency_key":"feedback-uuid"}
```

## 10. Suggested repository layout

```text
Vendor-onboarding/
├── app.py                        # Existing Streamlit entry point
├── config/
│   └── policy.yml
├── src/
│   ├── settings.py
│   ├── models/                    # Existing schemas/state + typed contracts
│   ├── database/                  # Existing repository/schema + migrations
│   ├── application/               # Lifecycle, authorization, command services
│   ├── services/
│   │   ├── extraction/            # Migrate existing extraction module safely
│   │   │   ├── facade.py
│   │   │   ├── router.py
│   │   │   ├── native.py
│   │   │   ├── ocr.py
│   │   │   ├── vision.py
│   │   │   └── fusion.py
│   │   ├── documents/             # Preprocess, render, storage adapters
│   │   ├── verification/          # Existing checks + dependency registry
│   │   ├── screening/             # Existing screening + provider adapters
│   │   ├── decision/              # Versioned rules
│   │   ├── resolution/            # Issues and feedback validation
│   │   └── notifications/         # Outbox delivery
│   ├── agents/
│   │   ├── assistant.py
│   │   ├── tools.py
│   │   └── prompts/
│   ├── workflow/
│   │   ├── graph.py
│   │   ├── nodes.py
│   │   ├── checkpoint.py
│   │   └── dependencies.py
│   ├── ui/                        # Vendor/reviewer views
│   └── observability/             # Redaction and metrics
├── tests/                         # Unit, integration, fixtures, E2E
├── evaluation/                    # Labelled cases, runners, reports
├── scripts/
└── docs/architecture.md
```

Names are conceptual. Preserve existing import paths with compatibility facades during module-to-package refactors; do not create a package and module with competing names. Keep existing tests passing before each migration.

## 11. Reliability, security and observability

- Bounded retries with exponential backoff/jitter for transient provider errors; no retry for invalid payload until fixed. Per-document request/page budget, timeout and circuit breaker. Provider errors map to typed outcomes.
- At-least-once processing with idempotent writes; unique event keys; durable feedback queue/reconciliation. Separate business transactions from checkpoint commits; reconcile orphaned events and interrupted runs. Outbox handles notification retries without repeating approvals.
- Authentication and role-based authorization for vendor, reviewer and administrator; tenant isolation on all repository queries. Short-lived authorized download links; private bucket; file-size and rate limits. Public V1 password barrier is not sufficient for real vendors.
- Minimize data sent to LLMs; no raw sensitive logs, prompts or trace payloads. Protect secrets and rotate compromised keys; plan HMAC fingerprint migration rather than casually changing the key. Treat malicious document/chat content as untrusted instructions.
- Record correlation IDs, stage duration, extractor method, model/prompt version, retries, token/cost metadata, issue reason counts and decision transitions. Metrics should be aggregated and contain no sensitive identifiers.

## 12. Evaluation and testing

Build labelled synthetic document sets across digital, scanned, rotated, blurred, table-heavy, wrong-type, conflicting, missing and visually anomalous documents. Separate development and held-out test sets by template/vendor family. Include clean negatives and ambiguous examples. Compare text-only, OCR-only and conditional hybrid extraction on identical inputs.

| Metric | Measurement |
|---|---|
| Field exact match | Correct normalized critical field / labelled fields |
| Extraction coverage | Required fields with grounded evidence / required fields |
| Evidence validity | Valid page/region or excerpt / returned citations |
| Conflict detection recall | Detected true conflicts / labelled conflicts |
| False approval rate | Invalid applications approved / invalid applications |
| False rejection rate | Valid applications rejected / valid applications |
| Pending resolution rate | Resolved eligible pending cases / eligible pending cases |
| Re-verification efficiency | Number of reused versus recomputed checks |
| Cost and latency | Provider cost per run, p50/p95 stage and total active latency |
| Workflow reliability | Resume success, duplicate side effects, crash recovery |

Mandatory scenarios: clean happy path; scanned evidence with OCR/VLM complement; OCR/VLM conflict; replacement bank proof resolves pending; stale feedback; unauthorized reviewer access; provider outage; restart during interrupt; replay feedback twice; hard blocklist rejection; new document invalidates dependent checks; document/chat prompt injection; expired screening before approval. Tests should assert deterministic decisions independently of chatbot wording. Mock providers in CI, opt in to live synthetic-provider tests. No performance claims until measured. Example release gate: zero false approvals in the critical regression suite (not proof of zero production risk).

## 13. Phased implementation roadmap

| Phase | Work | Completion gate |
|---|---|---|
| 0 — Baseline | Inspect code/schema, freeze V1 tests, add architecture and ADRs | Existing happy/pending/reject paths pass |
| 1 — Multimodal | Common extraction interface, page routing, vision adapter, candidate evidence and fusion | Scanned/conflicting synthetic tests pass; bounded cost |
| 2 — Durable state | Document storage references, revision tables, checkpointer, idempotent event writes | Restart/resume works without original UI session |
| 3 — HITL | Issue planner, interrupt/resume, structured corrections, dependency invalidation | Pending bank mismatch resolves without unrelated extraction |
| 4 — Chat and review | Scoped tools, secure forms, reviewer queue, explanations | Unauthorized tools fail; no chatbot approval capability |
| 5 — Evaluation | Labelled dataset, baseline/ablation comparison, telemetry and dashboard | Reproducible metrics and regression tests |
| 6 — Production extensions | Strong identity, external verification, worker/API, retention, monitoring | Security/provider review and reliability tests |

Implement one phase per coding-agent task. Give the agent the relevant sections, existing file paths, acceptance tests, and explicit instruction not to rewrite unrelated modules. Review diffs and run tests between phases. Start with Phase 1; V2 can remain Streamlit + Neon until the workflow and quality are proven.

## 14. Architectural decisions and trade-offs

- **Modular monolith vs microservices:** monolith chosen for cost and implementation simplicity; separate worker/API only when needed.
- **Conditional vision vs always-on vision:** conditional escalation chosen for cost/latency; evaluate on held-out data before tuning.
- **LangGraph checkpoints vs custom state machine:** checkpointing chosen to extend existing graph; business tables remain authoritative and reconciliation is required.
- **Rules vs agentic decisions:** deterministic rule engine is retained; agentic features interpret evidence and coordinate clarification, not approve vendors.
- **Vector database / RAG:** not required for structured application status or evidence retrieval. Optional policy-document RAG later, with versioned citations; never substitute retrieved prose for executable rules.
- **External verification:** interfaces proposed, not assumed available or free. Verify authorization and provider coverage before implementation.

## 15. MVP V2 acceptance checklist

- [ ] Native PDF and scanned inputs are routed correctly.
- [ ] Vision complements OCR and conflicts are persisted, not hidden.
- [ ] Every decision references checks, policy version and evidence.
- [ ] Pending issues are actionable and survive a server restart.
- [ ] Vendor can submit a secure correction through the conversational UI.
- [ ] Workflow resumes using only changed/expired dependencies where safe.
- [ ] Reviewer actions are authorized and audited.
- [ ] Duplicate commands do not create duplicate approvals or notifications.
- [ ] Critical missing evidence and provider failures never cause silent approval.
- [ ] Evaluation compares V1 and V2 using the same held-out synthetic cases.

## References and implementation notes

- Repository: https://github.com/ankeshwar004/Vendor-onboarding
- Existing workflow: https://github.com/ankeshwar004/Vendor-onboarding/blob/main/src/workflow/graph.py
- Existing README: https://github.com/ankeshwar004/Vendor-onboarding/blob/main/README.md

Only README and graph.py were inspected for this design; exact schema, service signatures, dependency versions and UI implementation need verification during Phase 0. Code samples are design-level pseudocode/contracts, not drop-in tested implementation. Model/provider choices and calibrated thresholds remain open decisions. Mermaid diagrams render in compatible Markdown viewers such as GitHub.
