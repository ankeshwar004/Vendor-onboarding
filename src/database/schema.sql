CREATE TABLE IF NOT EXISTS applications (
    id uuid PRIMARY KEY,
    thread_id uuid NOT NULL UNIQUE,
    current_run_id uuid,
    feedback_cycle integer NOT NULL DEFAULT 0 CHECK (feedback_cycle >= 0),
    status text NOT NULL DEFAULT 'SUBMITTED' CHECK
        (status IN ('SUBMITTED','PROCESSING','WAITING_VENDOR','WAITING_REVIEWER','COMPLETED','FAILED')),
    is_demo boolean NOT NULL DEFAULT false,
    scenario_key text,
    scenario_name text,
    demo_session_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS submissions (
    id uuid PRIMARY KEY,
    application_id uuid NOT NULL UNIQUE REFERENCES applications,
    parent_submission_id uuid REFERENCES submissions,
    legal_name text NOT NULL,
    normalized_legal_name text NOT NULL,
    contact_name text NOT NULL,
    contact_email text NOT NULL,
    contact_phone text NOT NULL,
    gstin text NOT NULL,
    pan text NOT NULL,
    bank_holder_name text NOT NULL,
    normalized_bank_holder_name text NOT NULL,
    account_fingerprint text,
    account_last4 varchar(4),
    ifsc text NOT NULL,
    is_demo boolean NOT NULL DEFAULT false,
    scenario_name text,
    demo_session_id uuid,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES applications,
    submission_id uuid NOT NULL REFERENCES submissions,
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    active boolean NOT NULL DEFAULT true,
    storage_backend text NOT NULL DEFAULT 'local' CHECK (storage_backend IN ('local','s3')),
    expected_type text NOT NULL,
    classified_type text,
    original_filename text NOT NULL,
    mime_type text NOT NULL,
    byte_size bigint NOT NULL CHECK (byte_size >= 0),
    sha256 char(64) NOT NULL,
    storage_path text,
    extraction_status text,
    classification_confidence real CHECK (classification_confidence BETWEEN 0 AND 1),
    page_count integer,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (application_id, expected_type, version)
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    id uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES applications,
    thread_id uuid NOT NULL,
    submission_id uuid NOT NULL REFERENCES submissions,
    status text NOT NULL DEFAULT 'RUNNING' CHECK (status IN ('RUNNING','WAITING_FEEDBACK','COMPLETED','FAILED')),
    current_stage text NOT NULL DEFAULT 'initialize',
    graph_version text NOT NULL,
    policy_version text NOT NULL,
    llm_model text,
    is_demo boolean NOT NULL DEFAULT false,
    scenario_name text,
    demo_session_id uuid,
    started_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    error_code text
);

ALTER TABLE applications
    DROP CONSTRAINT IF EXISTS applications_current_run_id_fkey;
ALTER TABLE applications
    ADD CONSTRAINT applications_current_run_id_fkey
    FOREIGN KEY (current_run_id) REFERENCES workflow_runs(id);

CREATE TABLE IF NOT EXISTS run_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES workflow_runs,
    sequence_no integer NOT NULL CHECK (sequence_no > 0),
    event_type text NOT NULL,
    stage text NOT NULL,
    status text NOT NULL,
    safe_payload jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, sequence_no)
);

CREATE TABLE IF NOT EXISTS extracted_fields (
    run_id uuid NOT NULL REFERENCES workflow_runs,
    document_id uuid NOT NULL REFERENCES documents,
    field_name text NOT NULL,
    value_masked text,
    normalized_hash text,
    confidence real CHECK (confidence BETWEEN 0 AND 1),
    page_number integer CHECK (page_number > 0),
    evidence_excerpt text,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, document_id, field_name)
);

CREATE TABLE IF NOT EXISTS extraction_candidates (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES workflow_runs,
    document_id uuid NOT NULL REFERENCES documents,
    field_name text NOT NULL,
    value_masked text,
    source text NOT NULL CHECK (source IN ('native_text','ocr','vision')),
    confidence real NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    ocr_confidence real CHECK (ocr_confidence BETWEEN 0 AND 1),
    page_number integer NOT NULL CHECK (page_number > 0),
    bbox jsonb,
    evidence_excerpt text NOT NULL DEFAULT '[redacted]',
    evidence_status text NOT NULL CHECK (evidence_status IN
        ('VERIFIED','CONFLICT','MISSING','LOW_CONFIDENCE','INVALID_FORMAT','UNVERIFIED')),
    model_id text,
    prompt_version text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS check_results (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES workflow_runs,
    check_code text NOT NULL,
    status text NOT NULL CHECK (status IN ('PASS','FAIL','UNKNOWN','NOT_APPLICABLE')),
    severity text NOT NULL CHECK (severity IN ('INFO','WARNING','PENDING','BLOCKING')),
    message text NOT NULL,
    submitted_value_masked text,
    extracted_value_masked text,
    similarity_score real CHECK (similarity_score BETWEEN 0 AND 100),
    document_id uuid REFERENCES documents,
    page_number integer CHECK (page_number > 0),
    evidence_excerpt text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS decisions (
    run_id uuid PRIMARY KEY REFERENCES workflow_runs,
    decision text NOT NULL CHECK (decision IN ('APPROVED','PENDING','REJECTED')),
    policy_version text NOT NULL,
    reason_codes jsonb NOT NULL,
    corrective_actions jsonb NOT NULL,
    summary text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS decision_history (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES workflow_runs,
    application_id uuid NOT NULL REFERENCES applications,
    feedback_cycle integer NOT NULL CHECK (feedback_cycle >= 0),
    decision text NOT NULL CHECK (decision IN ('APPROVED','PENDING','REJECTED')),
    policy_version text NOT NULL,
    reason_codes jsonb NOT NULL,
    corrective_actions jsonb NOT NULL,
    summary text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, feedback_cycle)
);

CREATE TABLE IF NOT EXISTS pending_issues (
    id uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES applications,
    run_id uuid NOT NULL REFERENCES workflow_runs,
    feedback_cycle integer NOT NULL CHECK (feedback_cycle >= 0),
    issue_type text NOT NULL,
    issue_code text NOT NULL,
    affected_field text,
    related_document_id uuid REFERENCES documents,
    reason text NOT NULL,
    required_action text NOT NULL,
    resolution_status text NOT NULL,
    responsible_actor text NOT NULL,
    supporting_evidence jsonb NOT NULL DEFAULT '[]',
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    UNIQUE (application_id, feedback_cycle, issue_code, affected_field, related_document_id)
);

CREATE TABLE IF NOT EXISTS feedback_events (
    id uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES applications,
    run_id uuid NOT NULL REFERENCES workflow_runs,
    issue_id uuid NOT NULL REFERENCES pending_issues,
    expected_cycle integer NOT NULL CHECK (expected_cycle >= 0),
    action text NOT NULL,
    actor_id text NOT NULL,
    actor_role text NOT NULL,
    safe_payload jsonb NOT NULL DEFAULT '{}',
    status text NOT NULL DEFAULT 'ACCEPTED',
    created_at timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);

CREATE TABLE IF NOT EXISTS vendors (
    id uuid PRIMARY KEY,
    source_submission_id uuid NOT NULL UNIQUE REFERENCES submissions,
    legal_name text NOT NULL,
    normalized_legal_name text NOT NULL,
    gstin text NOT NULL,
    pan text NOT NULL,
    account_fingerprint text,
    account_last4 varchar(4),
    ifsc text NOT NULL,
    status text NOT NULL DEFAULT 'ACTIVE',
    is_demo boolean NOT NULL DEFAULT false,
    demo_session_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS blocklist_entries (
    id uuid PRIMARY KEY,
    match_type text NOT NULL CHECK (match_type IN ('PAN','GSTIN','LEGAL_NAME')),
    match_value_normalized text NOT NULL,
    reason_code text NOT NULL,
    reason text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    is_demo boolean NOT NULL DEFAULT false,
    demo_session_id uuid,
    scenario_name text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS notifications (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES workflow_runs,
    channel text NOT NULL CHECK (channel IN ('IN_APP','SMTP')),
    recipient_masked text NOT NULL,
    subject text NOT NULL,
    body text NOT NULL,
    status text NOT NULL CHECK (status IN ('QUEUED','SENT','DELIVERED','FAILED')),
    provider_message_id text,
    failure_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    attempted_at timestamptz,
    delivered_at timestamptz,
    UNIQUE (run_id, channel)
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id uuid PRIMARY KEY,
    application_id uuid NOT NULL REFERENCES applications,
    actor_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('user','assistant','tool')),
    redacted_content text NOT NULL,
    tool_name text,
    safe_metadata jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS submissions_recent ON submissions (created_at DESC);
CREATE INDEX IF NOT EXISTS applications_recent ON applications (updated_at DESC);
CREATE INDEX IF NOT EXISTS documents_application_versions
    ON documents (application_id, expected_type, version DESC);
CREATE INDEX IF NOT EXISTS runs_recent ON workflow_runs (started_at DESC);
CREATE INDEX IF NOT EXISTS decision_lookup ON decisions (decision);
CREATE INDEX IF NOT EXISTS pending_issues_open
    ON pending_issues (application_id, resolution_status, feedback_cycle);
CREATE INDEX IF NOT EXISTS feedback_events_application
    ON feedback_events (application_id, created_at);
CREATE INDEX IF NOT EXISTS vendor_pan ON vendors (pan);
CREATE INDEX IF NOT EXISTS vendor_account ON vendors (account_fingerprint);
CREATE INDEX IF NOT EXISTS extraction_candidates_lookup
    ON extraction_candidates (run_id, document_id, field_name);
CREATE UNIQUE INDEX IF NOT EXISTS extraction_candidates_source_unique
    ON extraction_candidates (run_id, document_id, field_name, source, page_number);
CREATE UNIQUE INDEX IF NOT EXISTS check_results_run_code_unique
    ON check_results (run_id, check_code);
CREATE UNIQUE INDEX IF NOT EXISTS vendors_prod_gstin_unique
    ON vendors (gstin) WHERE NOT is_demo;
CREATE UNIQUE INDEX IF NOT EXISTS vendors_demo_gstin_unique
    ON vendors (demo_session_id, gstin) WHERE is_demo AND demo_session_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS active_blocklist_prod_key
    ON blocklist_entries (match_type, match_value_normalized) WHERE active AND NOT is_demo;
CREATE UNIQUE INDEX IF NOT EXISTS active_blocklist_demo_key
    ON blocklist_entries (demo_session_id, match_type, match_value_normalized)
    WHERE active AND is_demo AND demo_session_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS chat_messages_application
    ON chat_messages (application_id, created_at, id);
