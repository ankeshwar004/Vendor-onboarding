from importlib.resources import files
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from src.models.schemas import CheckResult, DecisionResult, DocumentExtraction, DocumentType, RunStatus, UploadedDocument
from src.utils.logger import mask_last_four


class VendorRepository:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def initialize_schema(self) -> None:
        self.conn.execute(files("src.database").joinpath("schema.sql").read_text(encoding="utf-8"))

    def create_submission(
        self, submission_id: UUID, *, legal_name: str,
        normalized_legal_name: str, contact_name: str, contact_email: str,
        contact_phone: str, gstin: str, pan: str, bank_holder_name: str,
        normalized_bank_holder_name: str, account_fingerprint: str | None,
        account_last4: str | None, ifsc: str, parent_submission_id: UUID | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO submissions
               (id, parent_submission_id, legal_name, normalized_legal_name, contact_name,
                contact_email, contact_phone, gstin, pan, bank_holder_name,
                normalized_bank_holder_name, account_fingerprint, account_last4, ifsc)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (submission_id, parent_submission_id, legal_name, normalized_legal_name,
             contact_name, contact_email, contact_phone, gstin, pan, bank_holder_name,
             normalized_bank_holder_name, account_fingerprint, account_last4, ifsc),
        )

    def add_document(self, submission_id: UUID, document: UploadedDocument) -> None:
        self.conn.execute(
            """INSERT INTO documents
               (id, submission_id, expected_type, original_filename, mime_type, byte_size,
                sha256, storage_path) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (document.document_id, submission_id, document.expected_type.value,
             document.original_filename, document.mime_type, document.byte_size,
             document.sha256, document.storage_path),
        )

    def create_run(
        self, run_id: UUID, submission_id: UUID, *,
        graph_version: str, policy_version: str, llm_model: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO workflow_runs (id, submission_id, graph_version, policy_version, llm_model)
               VALUES (%s,%s,%s,%s,%s)""",
            (run_id, submission_id, graph_version, policy_version, llm_model),
        )

    def get_run(self, run_id: UUID) -> dict | None:
        return self.conn.execute(
            """SELECT r.*, d.decision, d.summary AS decision_summary, d.reason_codes, d.corrective_actions
               FROM workflow_runs r LEFT JOIN decisions d ON d.run_id = r.id WHERE r.id = %s""",
            (run_id,),
        ).fetchone()

    def finish_run(self, run_id: UUID, status: RunStatus, error_code: str | None = None) -> None:
        if status == RunStatus.RUNNING:
            raise ValueError("A terminal run status is required")
        self.conn.execute(
            """UPDATE workflow_runs SET status = %s, error_code = %s, completed_at = now()
               WHERE id = %s AND status = 'RUNNING'""",
            (status.value, error_code, run_id),
        )

    def add_event(
        self, run_id: UUID, sequence_no: int, event_type: str, stage: str, status: str,
        *, safe_payload: dict | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO run_events (run_id, sequence_no, event_type, stage, status, safe_payload)
               VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id, sequence_no) DO NOTHING""",
            (run_id, sequence_no, event_type, stage, status, Jsonb(safe_payload or {})),
        )
        self.conn.execute("UPDATE workflow_runs SET current_stage = %s WHERE id = %s", (stage, run_id))

    def save_extraction(self, run_id: UUID, result: DocumentExtraction) -> None:
        status = "UNKNOWN" if result.classified_type == DocumentType.UNKNOWN else "CLASSIFIED"
        self.conn.execute(
            """UPDATE documents SET classified_type = %s, classification_confidence = %s,
               extraction_status = %s WHERE id = %s""",
            (result.classified_type.value, result.classification_confidence, status, result.document_id),
        )
        for name in ("legal_name", "pan", "gstin", "account_holder_name", "account_number", "ifsc"):
            field = getattr(result, name)
            if field is None or field.value is None or field.evidence is None:
                continue
            masked = mask_last_four(field.value) if name in {"pan", "gstin", "account_number"} else field.value
            self.conn.execute(
                """INSERT INTO extracted_fields
                   (run_id, document_id, field_name, value_masked, confidence, page_number, evidence_excerpt)
                   VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (run_id, result.document_id, name, masked, field.confidence, field.evidence.page_number, "[redacted]"),
            )

    def get_run_report(self, run_id: UUID) -> dict | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        return {
            "run": run,
            "events": self.list_events(run_id),
            "documents": self.conn.execute(
                """SELECT id, expected_type, classified_type, classification_confidence, extraction_status
                   FROM documents WHERE submission_id = %s ORDER BY expected_type, id""",
                (run["submission_id"],),
            ).fetchall(),
            "extractions": self.conn.execute(
                "SELECT * FROM extracted_fields WHERE run_id = %s ORDER BY document_id, field_name",
                (run_id,),
            ).fetchall(),
            "checks": self.conn.execute(
                "SELECT * FROM check_results WHERE run_id = %s ORDER BY check_code, id", (run_id,),
            ).fetchall(),
            "notifications": self.conn.execute(
                "SELECT * FROM notifications WHERE run_id = %s ORDER BY channel", (run_id,),
            ).fetchall(),
            "vendor_id": self.conn.execute(
                "SELECT id FROM vendors WHERE source_submission_id = %s", (run["submission_id"],),
            ).fetchone(),
        }

    def list_events(self, run_id: UUID) -> list[dict]:
        return self.conn.execute(
            "SELECT * FROM run_events WHERE run_id = %s ORDER BY sequence_no", (run_id,)
        ).fetchall()

    def list_recent_runs(self) -> list[dict]:
        return self.conn.execute(
            """SELECT r.id, r.status, r.started_at, d.decision
               FROM workflow_runs r LEFT JOIN decisions d ON d.run_id = r.id
               ORDER BY r.started_at DESC, r.id DESC LIMIT 100"""
        ).fetchall()

    def run_counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            """SELECT COALESCE(d.decision, r.status) AS outcome, COUNT(*) AS total
               FROM workflow_runs r LEFT JOIN decisions d ON d.run_id = r.id
               GROUP BY COALESCE(d.decision, r.status)"""
        ).fetchall()
        return {row["outcome"]: row["total"] for row in rows}

    def add_check(
        self, check_id: UUID, run_id: UUID, result: CheckResult,
        *, document_id: UUID | None = None, safe_evidence_excerpt: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO check_results
               (id, run_id, check_code, status, severity, message, submitted_value_masked,
                extracted_value_masked, similarity_score, document_id, page_number, evidence_excerpt)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING""",
            (check_id, run_id, result.check_code, result.status.value, result.severity.value,
             result.message, result.submitted_value_masked, result.extracted_value_masked,
             result.similarity_score, document_id, result.evidence.page_number if result.evidence else None,
             safe_evidence_excerpt),
        )

    def save_decision(self, run_id: UUID, result: DecisionResult) -> None:
        self.conn.execute(
            """INSERT INTO decisions (run_id, decision, policy_version, reason_codes, corrective_actions, summary)
               VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id) DO NOTHING""",
            (run_id, result.decision.value, result.policy_version, Jsonb(result.reason_codes),
             Jsonb(result.corrective_actions), result.summary),
        )

    def register_vendor(self, vendor_id: UUID, submission_id: UUID) -> None:
        self.conn.execute(
            """INSERT INTO vendors (id, source_submission_id, legal_name, normalized_legal_name,
                                    gstin, pan, account_fingerprint, account_last4, ifsc)
               SELECT %s, id, legal_name, normalized_legal_name, gstin, pan, account_fingerprint,
                      account_last4, ifsc FROM submissions WHERE id = %s
               ON CONFLICT (source_submission_id) DO NOTHING""",
            (vendor_id, submission_id),
        )

    def find_vendors(
        self, *, gstin: str | None = None, pan: str | None = None,
        account_fingerprint: str | None = None,
    ) -> list[dict]:
        return self.conn.execute(
            """SELECT * FROM vendors WHERE gstin = %s OR pan = %s OR account_fingerprint = %s""",
            (gstin or None, pan or None, account_fingerprint or None),
        ).fetchall()

    def list_active_blocklist(self) -> list[dict]:
        return self.conn.execute(
            "SELECT match_type, match_value_normalized FROM blocklist_entries WHERE active"
        ).fetchall()

    def add_notification(
        self, notification_id: UUID, run_id: UUID, *, channel: str,
        recipient_masked: str, subject: str, body: str, status: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO notifications (id, run_id, channel, recipient_masked, subject, body, status,
                                          delivered_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s = 'DELIVERED' THEN now() END)
               ON CONFLICT (run_id, channel) DO NOTHING""",
            (notification_id, run_id, channel, recipient_masked, subject, body, status, status),
        )
