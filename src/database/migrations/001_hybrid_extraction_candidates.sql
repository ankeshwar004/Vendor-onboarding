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

CREATE INDEX IF NOT EXISTS extraction_candidates_lookup
    ON extraction_candidates (run_id, document_id, field_name);
