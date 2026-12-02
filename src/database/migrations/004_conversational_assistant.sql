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

CREATE INDEX IF NOT EXISTS chat_messages_application
    ON chat_messages (application_id, created_at, id);
