from importlib.resources import files
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from src.models.schemas import CheckResult, DecisionResult, RunStatus, UploadedDocument


def initialize_schema(conn: Connection) -> None:
    conn.execute(files("src.database").joinpath("schema.sql").read_text(encoding="utf-8"))


def create_submission(
    conn: Connection, submission_id: UUID, *, legal_name: str,
    normalized_legal_name: str, contact_name: str, contact_email: str,
    contact_phone: str, gstin: str, pan: str, bank_holder_name: str,
    normalized_bank_holder_name: str, account_fingerprint: str | None,
    account_last4: str | None, ifsc: str, parent_submission_id: UUID | None = None,
) -> None:
    conn.execute(
        """INSERT INTO submissions
           (id, parent_submission_id, legal_name, normalized_legal_name, contact_name,
            contact_email, contact_phone, gstin, pan, bank_holder_name,
            normalized_bank_holder_name, account_fingerprint, account_last4, ifsc)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (submission_id, parent_submission_id, legal_name, normalized_legal_name,
         contact_name, contact_email, contact_phone, gstin, pan, bank_holder_name,
         normalized_bank_holder_name, account_fingerprint, account_last4, ifsc),
    )


def add_document(conn: Connection, submission_id: UUID, document: UploadedDocument) -> None:
    conn.execute(
        """INSERT INTO documents
           (id, submission_id, expected_type, original_filename, mime_type, byte_size,
            sha256, storage_path) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (document.document_id, submission_id, document.expected_type.value,
         document.original_filename, document.mime_type, document.byte_size,
         document.sha256, document.storage_path),
    )


def create_run(
    conn: Connection, run_id: UUID, submission_id: UUID, *,
    graph_version: str, policy_version: str, llm_model: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO workflow_runs (id, submission_id, graph_version, policy_version, llm_model)
           VALUES (%s,%s,%s,%s,%s)""",
        (run_id, submission_id, graph_version, policy_version, llm_model),
    )


def get_run(conn: Connection, run_id: UUID) -> dict | None:
    return conn.execute(
        """SELECT r.*, d.decision, d.summary AS decision_summary
           FROM workflow_runs r LEFT JOIN decisions d ON d.run_id = r.id WHERE r.id = %s""",
        (run_id,),
    ).fetchone()


def finish_run(conn: Connection, run_id: UUID, status: RunStatus, error_code: str | None = None) -> None:
    if status == RunStatus.RUNNING:
        raise ValueError("A terminal run status is required")
    conn.execute(
        """UPDATE workflow_runs SET status = %s, error_code = %s, completed_at = now()
           WHERE id = %s AND status = 'RUNNING'""",
        (status.value, error_code, run_id),
    )


def add_event(
    conn: Connection, run_id: UUID, sequence_no: int, event_type: str, stage: str, status: str,
) -> None:
    conn.execute(
        """INSERT INTO run_events (run_id, sequence_no, event_type, stage, status)
           VALUES (%s,%s,%s,%s,%s) ON CONFLICT (run_id, sequence_no) DO NOTHING""",
        (run_id, sequence_no, event_type, stage, status),
    )


def list_events(conn: Connection, run_id: UUID) -> list[dict]:
    return conn.execute(
        "SELECT * FROM run_events WHERE run_id = %s ORDER BY sequence_no", (run_id,)
    ).fetchall()


def add_check(
    conn: Connection, check_id: UUID, run_id: UUID, result: CheckResult,
    *, document_id: UUID | None = None, safe_evidence_excerpt: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO check_results
           (id, run_id, check_code, status, severity, message, submitted_value_masked,
            extracted_value_masked, similarity_score, document_id, page_number, evidence_excerpt)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING""",
        (check_id, run_id, result.check_code, result.status.value, result.severity.value,
         result.message, result.submitted_value_masked, result.extracted_value_masked,
         result.similarity_score, document_id, result.evidence.page_number if result.evidence else None,
         safe_evidence_excerpt),
    )


def save_decision(conn: Connection, run_id: UUID, result: DecisionResult) -> None:
    conn.execute(
        """INSERT INTO decisions (run_id, decision, policy_version, reason_codes, corrective_actions, summary)
           VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id) DO NOTHING""",
        (run_id, result.decision.value, result.policy_version, Jsonb(result.reason_codes),
         Jsonb(result.corrective_actions), result.summary),
    )


def register_vendor(conn: Connection, vendor_id: UUID, submission_id: UUID) -> None:
    conn.execute(
        """INSERT INTO vendors (id, source_submission_id, legal_name, normalized_legal_name,
                                gstin, pan, account_fingerprint, account_last4, ifsc)
           SELECT %s, id, legal_name, normalized_legal_name, gstin, pan, account_fingerprint,
                  account_last4, ifsc FROM submissions WHERE id = %s
           ON CONFLICT (source_submission_id) DO NOTHING""",
        (vendor_id, submission_id),
    )


def find_vendors(
    conn: Connection, *, gstin: str | None = None, pan: str | None = None,
    account_fingerprint: str | None = None,
) -> list[dict]:
    return conn.execute(
        """SELECT * FROM vendors WHERE gstin = %s OR pan = %s OR account_fingerprint = %s""",
        (gstin or None, pan or None, account_fingerprint or None),
    ).fetchall()


def list_active_blocklist(conn: Connection) -> list[dict]:
    return conn.execute(
        "SELECT match_type, match_value_normalized FROM blocklist_entries WHERE active"
    ).fetchall()


def add_notification(
    conn: Connection, notification_id: UUID, run_id: UUID, *, channel: str,
    recipient_masked: str, subject: str, body: str, status: str,
) -> None:
    conn.execute(
        """INSERT INTO notifications (id, run_id, channel, recipient_masked, subject, body, status,
                                      delivered_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s = 'DELIVERED' THEN now() END)
           ON CONFLICT (run_id, channel) DO NOTHING""",
        (notification_id, run_id, channel, recipient_masked, subject, body, status, status),
    )
