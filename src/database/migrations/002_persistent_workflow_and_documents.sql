CREATE TABLE IF NOT EXISTS applications (
    id uuid PRIMARY KEY,
    thread_id uuid NOT NULL UNIQUE,
    current_run_id uuid,
    status text NOT NULL DEFAULT 'SUBMITTED' CHECK
        (status IN ('SUBMITTED','PROCESSING','COMPLETED','FAILED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE submissions ADD COLUMN IF NOT EXISTS application_id uuid;
INSERT INTO applications (id, thread_id, status, created_at, updated_at)
SELECT id, id, 'COMPLETED', created_at, created_at FROM submissions
ON CONFLICT (id) DO NOTHING;
UPDATE submissions SET application_id = id WHERE application_id IS NULL;
ALTER TABLE submissions ALTER COLUMN application_id SET NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS submissions_application_unique ON submissions (application_id);
ALTER TABLE submissions DROP CONSTRAINT IF EXISTS submissions_application_id_fkey;
ALTER TABLE submissions ADD CONSTRAINT submissions_application_id_fkey
    FOREIGN KEY (application_id) REFERENCES applications(id);

ALTER TABLE documents ADD COLUMN IF NOT EXISTS application_id uuid;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS storage_backend text NOT NULL DEFAULT 'local';
UPDATE documents d SET application_id = s.application_id
FROM submissions s WHERE d.submission_id = s.id AND d.application_id IS NULL;
ALTER TABLE documents ALTER COLUMN application_id SET NOT NULL;
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_application_id_fkey;
ALTER TABLE documents ADD CONSTRAINT documents_application_id_fkey
    FOREIGN KEY (application_id) REFERENCES applications(id);
CREATE UNIQUE INDEX IF NOT EXISTS documents_application_type_version_unique
    ON documents (application_id, expected_type, version);
CREATE INDEX IF NOT EXISTS documents_application_versions
    ON documents (application_id, expected_type, version DESC);

ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS application_id uuid;
ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS thread_id uuid;
UPDATE workflow_runs r SET application_id = s.application_id, thread_id = a.thread_id
FROM submissions s JOIN applications a ON a.id = s.application_id
WHERE r.submission_id = s.id AND (r.application_id IS NULL OR r.thread_id IS NULL);
ALTER TABLE workflow_runs ALTER COLUMN application_id SET NOT NULL;
ALTER TABLE workflow_runs ALTER COLUMN thread_id SET NOT NULL;
ALTER TABLE workflow_runs DROP CONSTRAINT IF EXISTS workflow_runs_application_id_fkey;
ALTER TABLE workflow_runs ADD CONSTRAINT workflow_runs_application_id_fkey
    FOREIGN KEY (application_id) REFERENCES applications(id);
UPDATE applications a SET current_run_id = latest.id
FROM (
    SELECT DISTINCT ON (application_id) application_id, id
    FROM workflow_runs ORDER BY application_id, started_at DESC, id DESC
) latest WHERE latest.application_id = a.id;
ALTER TABLE applications DROP CONSTRAINT IF EXISTS applications_current_run_id_fkey;
ALTER TABLE applications ADD CONSTRAINT applications_current_run_id_fkey
    FOREIGN KEY (current_run_id) REFERENCES workflow_runs(id);
CREATE INDEX IF NOT EXISTS applications_recent ON applications (updated_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS check_results_run_code_unique
    ON check_results (run_id, check_code);
CREATE UNIQUE INDEX IF NOT EXISTS extraction_candidates_source_unique
    ON extraction_candidates (run_id, document_id, field_name, source, page_number);
