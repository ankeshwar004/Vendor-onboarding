ALTER TABLE applications ADD COLUMN IF NOT EXISTS feedback_cycle integer NOT NULL DEFAULT 0;
ALTER TABLE applications DROP CONSTRAINT IF EXISTS applications_status_check;
ALTER TABLE applications ADD CONSTRAINT applications_status_check CHECK
    (status IN ('SUBMITTED','PROCESSING','WAITING_VENDOR','WAITING_REVIEWER','COMPLETED','FAILED'));
ALTER TABLE workflow_runs DROP CONSTRAINT IF EXISTS workflow_runs_status_check;
ALTER TABLE workflow_runs ADD CONSTRAINT workflow_runs_status_check CHECK
    (status IN ('RUNNING','WAITING_FEEDBACK','COMPLETED','FAILED'));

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
    UNIQUE NULLS NOT DISTINCT
        (application_id, feedback_cycle, issue_code, affected_field, related_document_id)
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

CREATE INDEX IF NOT EXISTS pending_issues_open
    ON pending_issues (application_id, resolution_status, feedback_cycle);
CREATE INDEX IF NOT EXISTS feedback_events_application
    ON feedback_events (application_id, created_at);
