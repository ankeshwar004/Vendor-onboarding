# VendorGuard AI

Phases 1 and 2 provide configuration, PostgreSQL persistence, and deterministic vendor verification.

Use Python 3.11 or later and run these commands from the project root:

```powershell
python -m pip install -e ".[test]"
Copy-Item .env.example .env
```

Set `DATABASE_URL` to your PostgreSQL connection string and `APP_HMAC_SECRET` to a stable, randomly generated secret. Keep `.env` private. For a remote database, use verified TLS as supported by your provider.

```powershell
python -m scripts.init_db
python -m pytest -q
```

The initialization command connects to PostgreSQL and applies the schema. Repository functions use a connection from the pool so callers can group writes in a single transaction. Pass masked evidence and account fingerprints at the persistence boundary.

Set `TEST_DATABASE_URL` to a disposable database to run the PostgreSQL integration test. The test creates an isolated schema inside a transaction and rolls it back.

## Verification policy

Run commands from the repository root so `config/policy.yml` can be loaded. It contains the account length limits, document size limit, matching thresholds, and policy version.

Form validation checks identifier structure, the PAN embedded in the GSTIN, and upload metadata. Document verification compares extracted fields with the form and requires evidence for each field. This phase tests those comparisons with synthetic extraction records. PDF parsing and evidence verification against source pages belong to Phase 3.

Screening queries registered vendors and active internal blocklist entries in PostgreSQL. Treat activation as the point at which an internal entry has been verified. Exact PAN or GSTIN blocklist matches reject the submission. Name-only matches, discrepancies, and missing evidence require review. The checks establish internal consistency and do not verify records with government or banking authorities.
