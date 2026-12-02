# VendorGuard AI

VendorGuard AI combines PostgreSQL-backed onboarding and structured PDF extraction with a Streamlit operator console.

Use Python 3.11 or later and run these commands from the project root:

```powershell
python -m pip install -e ".[test]"
```

Copy `.env.example` to a private `.env`. Set `DATABASE_URL`, a stable random `APP_HMAC_SECRET`, and a separate stable random `CHECKPOINT_ENCRYPTION_KEY`. Keep `.env` private. For a remote database, use verified TLS as supported by your provider. Pool sizes, timeouts, and log level have defaults in `src/settings.py`.

```powershell
python -m scripts.init_db
python -m pytest -q
```

The initialization command connects to PostgreSQL and applies the schema. `VendorRepository` binds to a caller-managed connection from the pool so callers can group writes in a single transaction. Pass masked evidence and account fingerprints at the persistence boundary.

For an existing installation, apply only the ordered additive migrations:

```powershell
python -m scripts.migrate_db
```

Set `TEST_DATABASE_URL` to a disposable database to run the PostgreSQL integration test. The test creates an isolated schema inside a transaction and rolls it back.

## Verification policy

Run commands from the repository root so `config/policy.yml` can be loaded. It contains the account length limits, document size limit, matching thresholds, and policy version.

Form validation checks identifier structure, the PAN embedded in the GSTIN, and upload metadata. Email validation checks syntax only; it does not prove that a mailbox exists. Phone validation accepts normalized Indian mobile numbers beginning with 6–9. These structural checks do not verify official issuance, bank-account ownership, or contact ownership. Document verification compares extracted fields with the form and requires evidence for each field.

Screening queries registered vendors and active internal blocklist entries in PostgreSQL. Treat activation as the point at which an internal entry has been verified. Exact PAN or GSTIN blocklist matches reject the submission. Name-only matches, discrepancies, and missing evidence require review. The checks establish internal consistency and do not verify records with government or banking authorities.

## PDF extraction and local OCR

Set `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` to run live extraction. Choose a model and provider that support [OpenRouter structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs). The service sends machine-readable page text to OpenRouter and checks each returned excerpt against its cited page. Use synthetic documents for the smoke test.

Image-only pages in PDFs use local OCR before structured extraction. Install the [Tesseract OCR](https://tesseract-ocr.github.io/tessdoc/Installation.html) executable separately and ensure `tesseract` is on `PATH`; the Python package alone does not install the OCR engine. OCR confidence and rendering DPI are configured in `config/policy.yml`; `OCR_CONFIDENCE_THRESHOLD` may override the routing threshold without changing the pinned policy file. Low-confidence or unavailable OCR produces an unknown result requiring review—it never invents document values. Direct JPG/PNG uploads are intentionally not accepted; uploads remain PDF-only and PDF content is checked before processing.

Optional hybrid vision escalation uses the same OpenRouter credential and is disabled by default. Configure `ENABLE_VISION_LLM=true` and `VISION_LLM_MODEL` with an explicitly selected structured-output-capable vision model. `VISION_MAX_PAGES`, `VISION_IMAGE_DPI`, and `VISION_MAX_IMAGE_BYTES` bound image requests. `OPENROUTER_TIMEOUT_SECONDS` and `OPENROUTER_MAX_ATTEMPTS` bound both text and vision model calls. Model names and credentials are never hardcoded. Vision is used only when OCR is weak, mandatory fields are missing, or extraction is ambiguous; vision-only critical values remain pending until corroborated.

Create one `DocumentExtractor(settings, policy)` and call its `extract_document(data, document_id, expected_type)` method for each upload. It reuses structured-output Runnables, preserves source/page evidence candidates, and applies configured retry and page budgets. Run `python -m scripts.init_db` after upgrading an existing database; the additive migration is also recorded in `src/database/migrations/001_hybrid_extraction_candidates.sql`.

```powershell
python -m scripts.generate_fixtures
python -m pytest -q tests/test_extraction.py
$env:RUN_LIVE_OPENROUTER = "1"
python -m pytest -q tests/test_extraction.py -k live_openrouter
Remove-Item Env:RUN_LIVE_OPENROUTER
```

The live smoke test makes a provider request and can incur usage charges. Other extraction tests use mocked HTTP responses.

## Backend workflow

Build the workflow once with `build_graph(pool, settings, policy, provider)` from `src.workflow.graph`. `run_submission` accepts the existing `UploadContext` only at the ingress boundary: it verifies the SHA-256, writes immutable document versions to configured durable storage, and then invokes LangGraph with storage references. Upload bytes are never placed in checkpoints.

Every `WorkflowSubmission` receives stable application, thread, run, and submission UUIDs. The graph uses an encrypted PostgreSQL checkpointer keyed by the application `thread_id`. Use `get_workflow_state(runtime, application_id)` to retrieve checkpointed state and `resume_workflow(runtime, application_id)` to continue unfinished checkpoint tasks after a restart. Replaying a completed submission reads the existing checkpoint and does not repeat vendor registration or notification delivery.

Local development uses `DOCUMENT_STORAGE_BACKEND=local` and `DOCUMENT_STORAGE_LOCAL_DIR=.data/documents`. Local files survive application restarts only when that directory is on persistent disk. For a deployed instance with ephemeral disk, install `.[s3]` and configure the S3-compatible bucket, prefix, endpoint, region, and credentials documented in `.env.example`. Objects are content-addressed by application/document/version/SHA-256; database rows retain every version and active flag.

The graph writes the existing stage events and commits final decisions, approved vendor records, and in-app notifications transactionally. Unique database keys and conflict-safe repository writes prevent duplicates during replay. Use `VendorRepository(conn).get_run_report(run_id)` with the completed run ID to read the existing dashboard report.

### Pending resolution and feedback

A deterministic `PENDING` decision now creates structured issues and moves the run to `WAITING_FEEDBACK` instead of ending the workflow. The graph persists the pending decision, issues, current notification, and checkpoint before calling LangGraph `interrupt()`. `submit_feedback(...)` validates the application, open issue, actor role, expected feedback cycle, action shape, document hash, and feedback idempotency key before resuming with `Command(resume=...)`.

Supported actions are corrected form information, replacement documents, additional evidence, human-review requests, and authorized reviewer decisions. Reviewer decisions do not directly approve or reject an application: mandatory checks and the deterministic decision engine always run again. Configure `REVIEWER_ACCESS_PASSWORD` to expose reviewer actions in the demonstration UI. The shared-password Streamlit UI remains a demonstration boundary, not production identity management.

Field/document dependency mappings retain unrelated check results, invalidate affected results, and always rerun the final decision. `config/policy.yml` limits feedback cycles through `max_feedback_cycles`; exhausted vendor cycles route to an authorized reviewer. Decision, issue, and feedback history remain in PostgreSQL. Apply `003_pending_resolution.sql`, `004_conversational_assistant.sql`, and `005_demo_scenarios.sql` through:

```powershell
python -m scripts.migrate_db
```

### Demo scenarios and isolation

Open **Demo scenarios** (`src/ui/demo.py` and `src/services/demo.py`) to inspect and run five isolated synthetic case-study scenarios from `tests/fixtures/scenarios.json`:

0. **Scenario 0 — Happy Path (`happy_path`):** Consistent synthetic vendor form and PDFs (`gst_certificate.pdf`, `pan_document.pdf`, `bank_proof.pdf`) → `APPROVED`.
1. **Scenario 1 — Bank Account Mismatch (`bank_account_mismatch`):** Valid PDFs with inconsistent form account number (`000999888` vs `000123456`) → `PENDING` (`ACCOUNT_DOC_MATCH`), then resolved via **Open Assistant** and selective re-verification → `APPROVED`.
2. **Scenario 2 — Wrong Document Uploaded (`wrong_document`):** `pan_document.pdf` in the `GST_CERTIFICATE` slot → `PENDING` (`DOC_TYPE_MATCH_GST_CERTIFICATE`), then replaced with `gst_certificate.pdf` via **Open Assistant** → `APPROVED`.
3. **Scenario 3 — Low-Quality Scanned Document (`low_quality_scan`):** Degraded image-only `degraded_gst_scan.pdf` with no text layer → local OCR and conditional Vision LLM escalation; approves only if corroborated evidence passes policy, otherwise `PENDING` requesting a clearer document.
4. **Scenario 4 — Blocklisted Vendor (`blocklisted_vendor`):** Consistent synthetic Horizon Supplies details and PDFs with an isolated demo `blocklist_entries` PAN seed (`KLMNO5678P`) → `REJECTED` (`BLOCKLIST_IDENTIFIER_MATCH`).

Demo runs carry `is_demo=True`, `scenario_name`, and a fresh `demo_session_id` so repeated demo runs and demo blocklist seeds are isolated from manual submissions and prior demo sessions. Regenerate all synthetic PDFs with `python -m scripts.generate_fixtures`.

### Conversational onboarding assistant

The **Vendor assistant** workspace view (`src/ui/assistant.py`, `src/workflow/assistant.py`, and `src/services/assistant.py`) provides an application-scoped LangGraph tool-calling assistant kept separate from `VendorOnboardingState` and onboarding checkpoints:

- **Tools (`build_assistant_tools`):** `get_application_status`, `get_pending_issues`, `get_document_status`, `get_decision_explanation`, `propose_field_update`, `request_document`, `submit_feedback`, `request_reverification`, and `escalate_to_reviewer`. No `approve_vendor` or `reject_vendor` tool exists, and the assistant cannot override deterministic policy decisions.
- **Security and privacy:** Sensitive identifiers (PAN, GSTIN, IFSC, email, phone, and bank account numbers) are redacted before persisting to `chat_messages` (`004_conversational_assistant.sql`) and before passing history to the model. Field updates and replacement PDFs are collected only through Streamlit's secure forms and uploaders, never in free-text chat.
- **Confirmation and scope:** Mutating actions require explicit confirmation (`confirmed=True` after an explicit confirmation prompt or UI confirmation button) and enforce application ownership on the server. When OpenRouter is unconfigured or unavailable, the assistant falls back to a deterministic summary grounded in PostgreSQL without faking LLM responses.

The workflow tests use an isolated PostgreSQL schema and remove that test schema afterward. Set `TEST_DATABASE_URL` to a database where the test role can create schemas. To explicitly use the configured `DATABASE_URL` for this isolation test, set `RUN_CONFIGURED_WORKFLOW_DB=1`. The standard workflow integration tests mock the provider. To run the live end-to-end happy path with synthetic PDFs, configure the OpenRouter key and model, set `RUN_LIVE_OPENROUTER=1`, and run `python -m pytest -q tests/test_workflow.py -k live_workflow_happy_path`.

## Streamlit console

After initializing the PostgreSQL schema, start the console from the repository root:

```powershell
python -m streamlit run app.py --server.address 127.0.0.1
```

Submit a vendor to see workflow stage completions as they happen. Open **Run dashboard** to retrieve the persisted report by run ID, including after refreshing the browser. **Vendor inbox** displays the notification stored for the selected run. For local use, the password gate is disabled when `APP_ACCESS_PASSWORD` is unset. Public deployments must configure it; this is a minimal shared-password barrier for a demo, not multi-user authentication.

## Deploy to Neon and Streamlit Community Cloud

The deployment keeps PostgreSQL as the source of truth and runs the existing Streamlit/LangGraph application unchanged. Use only the synthetic fixtures in `tests/fixtures/documents` for a public demonstration. Do not submit real vendor, identity, tax, or bank data to a public demo.

### 1. Prepare Neon PostgreSQL

1. Create a Neon project and database manually.
2. In the Neon dashboard, copy a pooled PostgreSQL connection string. Keep its TLS parameters, including `sslmode=require` (and `channel_binding=require` when Neon includes it).
3. From a trusted local checkout, temporarily set the Neon URL and the application HMAC secret, then initialize the idempotent schema:

   ```powershell
   $env:DATABASE_URL = "postgresql://USER:PASSWORD@HOST/DATABASE?sslmode=require&channel_binding=require"
   $env:APP_HMAC_SECRET = "GENERATE-A-LONG-RANDOM-VALUE"
   python -m scripts.init_db
   Remove-Item Env:DATABASE_URL
   Remove-Item Env:APP_HMAC_SECRET
   ```

4. Confirm the command exits successfully. It applies `src/database/schema.sql` and can safely be run again. Do not use a production database for automated integration tests because those tests require schema-creation privileges.

The connection pool passes the Neon URI and its TLS query parameters directly to psycopg. For a small Community Cloud instance, leave the default pool size (`1` to `4`) unless the Neon plan requires a lower limit.

### 2. Configure Streamlit secrets

Push the repository to a private GitHub repository without `.env` or `.streamlit/secrets.toml`. In Streamlit Community Cloud, create an app with:

- Repository: the VendorGuard repository
- Branch: the branch containing these deployment files
- Main file path: `app.py`
- Python: 3.11 or later

In **Advanced settings → Secrets**, add root-level TOML values:

```toml
DATABASE_URL = "postgresql://USER:PASSWORD@HOST/DATABASE?sslmode=require&channel_binding=require"
APP_HMAC_SECRET = "GENERATE-A-LONG-STABLE-RANDOM-VALUE"
CHECKPOINT_ENCRYPTION_KEY = "GENERATE-A-DIFFERENT-LONG-STABLE-RANDOM-VALUE"
OPENROUTER_API_KEY = "YOUR-OPENROUTER-KEY"
OPENROUTER_MODEL = "A-STRUCTURED-OUTPUT-CAPABLE-MODEL"
OPENROUTER_TIMEOUT_SECONDS = "20"
OPENROUTER_MAX_ATTEMPTS = "2"
ENABLE_VISION_LLM = "false"
VISION_LLM_MODEL = "A-STRUCTURED-OUTPUT-CAPABLE-VISION-MODEL"
VISION_MAX_PAGES = "2"
VISION_IMAGE_DPI = "200"
VISION_MAX_IMAGE_BYTES = "2000000"
OCR_CONFIDENCE_THRESHOLD = "0.60"
DOCUMENT_STORAGE_BACKEND = "s3"
DOCUMENT_STORAGE_S3_BUCKET = "YOUR-PRIVATE-BUCKET"
DOCUMENT_STORAGE_S3_PREFIX = "vendor-guard"
DOCUMENT_STORAGE_S3_ENDPOINT_URL = "YOUR-S3-COMPATIBLE-ENDPOINT"
DOCUMENT_STORAGE_S3_REGION = "YOUR-REGION"
DOCUMENT_STORAGE_S3_ACCESS_KEY_ID = "YOUR-ACCESS-KEY"
DOCUMENT_STORAGE_S3_SECRET_ACCESS_KEY = "YOUR-SECRET-KEY"
APP_ACCESS_PASSWORD = "A-SEPARATE-LONG-DEMO-PASSWORD"
```

Root-level Streamlit secrets are exposed to the application as environment variables. `Settings` reads the database, checkpoint, and document-storage settings; `OpenRouterSettings` reads `OPENROUTER_*`; and `VisionSettings` reads the vision/OCR routing variables. Keep both application keys stable: changing `APP_HMAC_SECRET` changes duplicate-detection fingerprints, while changing `CHECKPOINT_ENCRYPTION_KEY` makes existing checkpoints unreadable. `APP_ACCESS_PASSWORD` enables the shared-password gate and should be different from every other secret.

### 3. Deploy and verify

Streamlit Community Cloud installs Python dependencies from `requirements.txt` and Linux OCR packages from `packages.txt`. Tesseract is discovered through Linux `PATH`; no Windows-specific executable path is configured. `.streamlit/config.toml` enables headless mode and XSRF protection without fixing a local address or port.

After the app starts:

1. Sign in with the configured demo access password.
2. Submit only the synthetic happy-path combination: `gst_certificate.pdf`, `pan_document.pdf`, and `bank_proof.pdf` from `tests/fixtures/documents`, with matching synthetic form values.
3. Confirm the run appears in **Run dashboard** and the in-app message appears in **Vendor inbox**.
4. Confirm a scanned synthetic fixture invokes OCR and that provider failures result in `PENDING`, never `APPROVED`.
5. Review the app and Neon logs without printing secrets, raw PDF text, full PAN/GSTIN, or full account numbers.

Community Cloud is suitable for this protected synthetic MVP, not for collecting real vendor data. Before processing real information, add organization-grade identity/access management, retention and deletion controls, encrypted document storage, privacy review, monitoring, and a private deployment boundary.
