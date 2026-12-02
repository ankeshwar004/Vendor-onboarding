ALTER TABLE applications ADD COLUMN IF NOT EXISTS is_demo boolean NOT NULL DEFAULT false;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS scenario_key text;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS scenario_name text;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS demo_session_id uuid;

ALTER TABLE submissions ADD COLUMN IF NOT EXISTS is_demo boolean NOT NULL DEFAULT false;
ALTER TABLE submissions ADD COLUMN IF NOT EXISTS scenario_name text;
ALTER TABLE submissions ADD COLUMN IF NOT EXISTS demo_session_id uuid;

ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS is_demo boolean NOT NULL DEFAULT false;
ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS scenario_name text;
ALTER TABLE workflow_runs ADD COLUMN IF NOT EXISTS demo_session_id uuid;

ALTER TABLE vendors ADD COLUMN IF NOT EXISTS is_demo boolean NOT NULL DEFAULT false;
ALTER TABLE vendors ADD COLUMN IF NOT EXISTS demo_session_id uuid;
ALTER TABLE vendors DROP CONSTRAINT IF EXISTS vendors_gstin_key;

ALTER TABLE blocklist_entries ADD COLUMN IF NOT EXISTS is_demo boolean NOT NULL DEFAULT false;
ALTER TABLE blocklist_entries ADD COLUMN IF NOT EXISTS demo_session_id uuid;
ALTER TABLE blocklist_entries ADD COLUMN IF NOT EXISTS scenario_name text;

DROP INDEX IF EXISTS active_blocklist_key;

CREATE UNIQUE INDEX IF NOT EXISTS vendors_prod_gstin_unique
    ON vendors (gstin) WHERE NOT is_demo;
CREATE UNIQUE INDEX IF NOT EXISTS vendors_demo_gstin_unique
    ON vendors (demo_session_id, gstin) WHERE is_demo AND demo_session_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS active_blocklist_prod_key
    ON blocklist_entries (match_type, match_value_normalized) WHERE active AND NOT is_demo;
CREATE UNIQUE INDEX IF NOT EXISTS active_blocklist_demo_key
    ON blocklist_entries (demo_session_id, match_type, match_value_normalized)
    WHERE active AND is_demo AND demo_session_id IS NOT NULL;
