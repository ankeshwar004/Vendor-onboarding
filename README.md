# VendorGuard AI

VendorGuard AI combines PostgreSQL-backed onboarding and structured PDF extraction with a Streamlit operator console.

Use Python 3.11 or later and run these commands from the project root:

```powershell
python -m pip install -e ".[test]"
```

Create a private `.env` in the repository root if one is missing. Set `DATABASE_URL` to your PostgreSQL connection string and `APP_HMAC_SECRET` to a stable, randomly generated secret. Keep `.env` private. For a remote database, use verified TLS as supported by your provider. Pool sizes, timeouts, and log level have defaults in `src/settings.py`.

```powershell
python -m scripts.init_db
python -m pytest -q
```

The initialization command connects to PostgreSQL and applies the schema. `VendorRepository` binds to a caller-managed connection from the pool so callers can group writes in a single transaction. Pass masked evidence and account fingerprints at the persistence boundary.

Set `TEST_DATABASE_URL` to a disposable database to run the PostgreSQL integration test. The test creates an isolated schema inside a transaction and rolls it back.

## Verification policy

Run commands from the repository root so `config/policy.yml` can be loaded. It contains the account length limits, document size limit, matching thresholds, and policy version.

Form validation checks identifier structure, the PAN embedded in the GSTIN, and upload metadata. Email validation checks syntax only; it does not prove that a mailbox exists. Phone validation accepts normalized Indian mobile numbers beginning with 6–9. These structural checks do not verify official issuance, bank-account ownership, or contact ownership. Document verification compares extracted fields with the form and requires evidence for each field.

Screening queries registered vendors and active internal blocklist entries in PostgreSQL. Treat activation as the point at which an internal entry has been verified. Exact PAN or GSTIN blocklist matches reject the submission. Name-only matches, discrepancies, and missing evidence require review. The checks establish internal consistency and do not verify records with government or banking authorities.

## PDF extraction and local OCR

Set `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` to run live extraction. Choose a model and provider that support [OpenRouter structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs). The service sends machine-readable page text to OpenRouter and checks each returned excerpt against its cited page. Use synthetic documents for the smoke test.

Image-only pages in PDFs use local OCR before structured extraction. Install the [Tesseract OCR](https://tesseract-ocr.github.io/tessdoc/Installation.html) executable separately and ensure `tesseract` is on `PATH`; the Python package alone does not install the OCR engine. OCR confidence and rendering DPI are configured in `config/policy.yml`. Low-confidence or unavailable OCR produces an unknown result requiring review—it never invents document values. Direct JPG/PNG uploads are intentionally not accepted; uploads remain PDF-only and PDF content is checked before processing.

Create one `DocumentExtractor(settings, policy)` and call its `extract_document(data, document_id, expected_type)` method for each upload. It reuses a LangChain structured-output Runnable and keeps the total request budget to two attempts per document.

```powershell
python -m scripts.generate_fixtures
python -m pytest -q tests/test_extraction.py
$env:RUN_LIVE_OPENROUTER = "1"
python -m pytest -q tests/test_extraction.py -k live_openrouter
Remove-Item Env:RUN_LIVE_OPENROUTER
```

The live smoke test makes a provider request and can incur usage charges. Other extraction tests use mocked HTTP responses.

## Backend workflow

Build the workflow once with `build_graph(pool, settings, policy, provider)` from `src.workflow.graph`. Submit through `run_submission` with a `WorkflowSubmission` and an `UploadContext` mapping document IDs to PDF bytes. The graph uses upload metadata, SHA-256, and the supplied bytes to identify usable documents. It writes stage events as it runs and commits the final decision, approved vendor record, and delivered in-app notification together. Use `VendorRepository(conn).get_run_report(run_id)` with the completed run ID to read the stored report.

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
OPENROUTER_API_KEY = "YOUR-OPENROUTER-KEY"
OPENROUTER_MODEL = "A-STRUCTURED-OUTPUT-CAPABLE-MODEL"
APP_ACCESS_PASSWORD = "A-SEPARATE-LONG-DEMO-PASSWORD"
```

Root-level Streamlit secrets are exposed to the application as environment variables. `Settings` reads `DATABASE_URL` and `APP_HMAC_SECRET`, while `OpenRouterSettings` reads `OPENROUTER_API_KEY` and `OPENROUTER_MODEL`. Keep `APP_HMAC_SECRET` stable: changing it changes bank-account fingerprints used for duplicate detection. `APP_ACCESS_PASSWORD` enables the shared-password gate and should be different from every other secret.

### 3. Deploy and verify

Streamlit Community Cloud installs Python dependencies from `requirements.txt` and Linux OCR packages from `packages.txt`. Tesseract is discovered through Linux `PATH`; no Windows-specific executable path is configured. `.streamlit/config.toml` enables headless mode and XSRF protection without fixing a local address or port.

After the app starts:

1. Sign in with the configured demo access password.
2. Submit only the synthetic happy-path combination: `gst_certificate.pdf`, `pan_document.pdf`, and `bank_proof.pdf` from `tests/fixtures/documents`, with matching synthetic form values.
3. Confirm the run appears in **Run dashboard** and the in-app message appears in **Vendor inbox**.
4. Confirm a scanned synthetic fixture invokes OCR and that provider failures result in `PENDING`, never `APPROVED`.
5. Review the app and Neon logs without printing secrets, raw PDF text, full PAN/GSTIN, or full account numbers.

Community Cloud is suitable for this protected synthetic MVP, not for collecting real vendor data. Before processing real information, add organization-grade identity/access management, retention and deletion controls, encrypted document storage, privacy review, monitoring, and a private deployment boundary.
