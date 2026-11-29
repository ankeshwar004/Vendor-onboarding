CREATE TABLE IF NOT EXISTS submissions (
    id uuid PRIMARY KEY,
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
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    submission_id uuid NOT NULL REFERENCES submissions,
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
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    id uuid PRIMARY KEY,
    submission_id uuid NOT NULL REFERENCES submissions,
    status text NOT NULL DEFAULT 'RUNNING' CHECK (status IN ('RUNNING','COMPLETED','FAILED')),
    current_stage text NOT NULL DEFAULT 'initialize',
    graph_version text NOT NULL,
    policy_version text NOT NULL,
    llm_model text,
    started_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    error_code text
);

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

CREATE TABLE IF NOT EXISTS vendors (
    id uuid PRIMARY KEY,
    source_submission_id uuid NOT NULL UNIQUE REFERENCES submissions,
    legal_name text NOT NULL,
    normalized_legal_name text NOT NULL,
    gstin text NOT NULL UNIQUE,
    pan text NOT NULL,
    account_fingerprint text,
    account_last4 varchar(4),
    ifsc text NOT NULL,
    status text NOT NULL DEFAULT 'ACTIVE',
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

CREATE INDEX IF NOT EXISTS submissions_recent ON submissions (created_at DESC);
CREATE INDEX IF NOT EXISTS runs_recent ON workflow_runs (started_at DESC);
CREATE INDEX IF NOT EXISTS decision_lookup ON decisions (decision);
CREATE INDEX IF NOT EXISTS vendor_pan ON vendors (pan);
CREATE INDEX IF NOT EXISTS vendor_account ON vendors (account_fingerprint);
CREATE UNIQUE INDEX IF NOT EXISTS active_blocklist_key
    ON blocklist_entries (match_type, match_value_normalized) WHERE active;
