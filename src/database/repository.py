from importlib.resources import files
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from src.models.schemas import (
    CheckResult, DecisionResult, DocumentExtraction, DocumentType, FeedbackActor,
    FeedbackCommand, PendingIssue, RunStatus, UploadedDocument, VendorSubmissionInput,
)
from src.utils.logger import mask_last_four


class VendorRepository:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def initialize_schema(self) -> None:
        existing = self.conn.execute("SELECT to_regclass('submissions') AS table_name").fetchone()
        if not existing or existing["table_name"] is None:
            self.conn.execute(files("src.database").joinpath("schema.sql").read_text(encoding="utf-8"))
        self.apply_migrations()

    def apply_migrations(self) -> None:
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                   name text PRIMARY KEY,
                   applied_at timestamptz NOT NULL DEFAULT now()
               )"""
        )
        migration_dir = files("src.database").joinpath("migrations")
        for migration in sorted(
            (item for item in migration_dir.iterdir() if item.name.endswith(".sql")),
            key=lambda item: item.name,
        ):
            exists = self.conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = %s", (migration.name,),
            ).fetchone()
            if exists:
                continue
            self.conn.execute(migration.read_text(encoding="utf-8"))
            self.conn.execute(
                "INSERT INTO schema_migrations (name) VALUES (%s)", (migration.name,),
            )

    def create_application(
        self, application_id: UUID, thread_id: UUID, *,
        is_demo: bool = False, scenario_key: str | None = None,
        scenario_name: str | None = None, demo_session_id: UUID | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO applications
               (id, thread_id, is_demo, scenario_key, scenario_name, demo_session_id)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (id) DO NOTHING""",
            (application_id, thread_id, is_demo, scenario_key, scenario_name, demo_session_id),
        )

    def get_application(self, application_id: UUID) -> dict | None:
        return self.conn.execute(
            "SELECT * FROM applications WHERE id = %s", (application_id,),
        ).fetchone()

    def create_submission(
        self, submission_id: UUID, *, legal_name: str,
        normalized_legal_name: str, contact_name: str, contact_email: str,
        contact_phone: str, gstin: str, pan: str, bank_holder_name: str,
        normalized_bank_holder_name: str, account_fingerprint: str | None,
        account_last4: str | None, ifsc: str, parent_submission_id: UUID | None = None,
        application_id: UUID | None = None, is_demo: bool = False,
        scenario_name: str | None = None, demo_session_id: UUID | None = None,
    ) -> None:
        application_id = application_id or submission_id
        self.create_application(
            application_id, application_id, is_demo=is_demo,
            scenario_name=scenario_name, demo_session_id=demo_session_id,
        )
        self.conn.execute(
            """INSERT INTO submissions
               (id, application_id, parent_submission_id, legal_name, normalized_legal_name, contact_name,
                contact_email, contact_phone, gstin, pan, bank_holder_name,
                normalized_bank_holder_name, account_fingerprint, account_last4, ifsc,
                is_demo, scenario_name, demo_session_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (id) DO NOTHING""",
            (submission_id, application_id, parent_submission_id, legal_name, normalized_legal_name,
             contact_name, contact_email, contact_phone, gstin, pan, bank_holder_name,
             normalized_bank_holder_name, account_fingerprint, account_last4, ifsc,
             is_demo, scenario_name, demo_session_id),
        )

    def add_document(
        self, submission_id: UUID, document: UploadedDocument, *,
        application_id: UUID | None = None, storage_backend: str = "local",
    ) -> None:
        if application_id is None:
            row = self.conn.execute(
                "SELECT application_id FROM submissions WHERE id = %s", (submission_id,),
            ).fetchone()
            application_id = row["application_id"]
        self.conn.execute(
            """INSERT INTO documents
               (id, application_id, submission_id, version, storage_backend, expected_type,
                original_filename, mime_type, byte_size, sha256, storage_path)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (id) DO NOTHING""",
            (document.document_id, application_id, submission_id, document.version,
             storage_backend, document.expected_type.value,
             document.original_filename, document.mime_type, document.byte_size,
             document.sha256, document.storage_path),
        )

    def create_run(
        self, run_id: UUID, submission_id: UUID, *,
        graph_version: str, policy_version: str, llm_model: str | None = None,
        application_id: UUID | None = None, thread_id: UUID | None = None,
        is_demo: bool = False, scenario_name: str | None = None,
        demo_session_id: UUID | None = None,
    ) -> None:
        if application_id is None or thread_id is None:
            row = self.conn.execute(
                """SELECT s.application_id, a.thread_id FROM submissions s
                   JOIN applications a ON a.id = s.application_id WHERE s.id = %s""",
                (submission_id,),
            ).fetchone()
            application_id = application_id or row["application_id"]
            thread_id = thread_id or row["thread_id"]
        self.conn.execute(
            """INSERT INTO workflow_runs
               (id, application_id, thread_id, submission_id, graph_version, policy_version, llm_model,
                is_demo, scenario_name, demo_session_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING""",
            (run_id, application_id, thread_id, submission_id, graph_version, policy_version, llm_model,
             is_demo, scenario_name, demo_session_id),
        )
        self.conn.execute(
            """UPDATE applications a SET current_run_id = %s,
                   status = CASE WHEN r.status = 'RUNNING' THEN 'PROCESSING' ELSE r.status END,
                   updated_at = now()
               FROM workflow_runs r WHERE a.id = %s AND r.id = %s""",
            (run_id, application_id, run_id),
        )

    def get_run(self, run_id: UUID) -> dict | None:
        return self.conn.execute(
            """SELECT r.*, d.decision, d.summary AS decision_summary, d.reason_codes, d.corrective_actions,
                      a.scenario_key, a.feedback_cycle,
                      EXTRACT(EPOCH FROM (COALESCE(r.completed_at, now()) - r.started_at)) AS duration_seconds
               FROM workflow_runs r
               LEFT JOIN applications a ON a.id = r.application_id
               LEFT JOIN decisions d ON d.run_id = r.id
               WHERE r.id = %s""",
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
        self.conn.execute(
            """UPDATE applications a SET status = %s, updated_at = now()
               FROM workflow_runs r WHERE r.id = %s AND a.id = r.application_id""",
            (status.value, run_id),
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
        for candidate in result.candidates:
            value = candidate.value or ""
            masked = (
                mask_last_four(value)
                if candidate.field_name in {"pan", "gstin", "account_number"}
                else value
            )
            status = result.field_statuses.get(candidate.field_name, "UNVERIFIED")
            self.conn.execute(
                """INSERT INTO extraction_candidates
                   (run_id, document_id, field_name, value_masked, source, confidence,
                    ocr_confidence, page_number, bbox, evidence_excerpt, evidence_status,
                    model_id, prompt_version)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (run_id, document_id, field_name, source, page_number)
                   DO NOTHING""",
                (run_id, result.document_id, candidate.field_name, masked,
                 candidate.source.value, candidate.confidence, candidate.ocr_confidence,
                 candidate.page_number, Jsonb(candidate.bbox) if candidate.bbox else None,
                 "[redacted]", status.value if hasattr(status, "value") else status,
                 candidate.model_id, candidate.prompt_version),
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
            "extraction_candidates": self.conn.execute(
                """SELECT id, document_id, field_name, value_masked, source, confidence,
                          ocr_confidence, page_number, bbox, evidence_status, model_id,
                          prompt_version, created_at
                   FROM extraction_candidates WHERE run_id = %s
                   ORDER BY document_id, field_name, source, id""",
                (run_id,),
            ).fetchall(),
            "checks": self.conn.execute(
                "SELECT * FROM check_results WHERE run_id = %s ORDER BY check_code, id", (run_id,),
            ).fetchall(),
            "notifications": self.conn.execute(
                "SELECT * FROM notifications WHERE run_id = %s ORDER BY channel", (run_id,),
            ).fetchall(),
            "pending_issues": self.conn.execute(
                """SELECT * FROM pending_issues WHERE run_id = %s
                   ORDER BY feedback_cycle, created_at, id""", (run_id,),
            ).fetchall(),
            "feedback_history": self.conn.execute(
                """SELECT * FROM feedback_events WHERE run_id = %s
                   ORDER BY created_at, id""", (run_id,),
            ).fetchall(),
            "decision_history": self.conn.execute(
                """SELECT * FROM decision_history WHERE run_id = %s
                   ORDER BY feedback_cycle, id""", (run_id,),
            ).fetchall(),
            "vendor_id": self.conn.execute(
                "SELECT id FROM vendors WHERE source_submission_id = %s", (run["submission_id"],),
            ).fetchone(),
        }

    def list_events(self, run_id: UUID) -> list[dict]:
        return self.conn.execute(
            "SELECT * FROM run_events WHERE run_id = %s ORDER BY sequence_no", (run_id,)
        ).fetchall()

    def list_recent_runs(self, *, origin: str | None = None) -> list[dict]:
        where = ""
        if origin == "demo":
            where = "WHERE r.is_demo"
        elif origin == "manual":
            where = "WHERE NOT r.is_demo"
        return self.conn.execute(
            f"""SELECT r.id, r.application_id, r.status, r.started_at, r.completed_at,
                       r.is_demo, r.scenario_name, d.decision, d.summary AS decision_summary,
                       d.reason_codes, a.feedback_cycle, s.legal_name,
                       CASE WHEN r.completed_at IS NOT NULL
                            THEN EXTRACT(EPOCH FROM (r.completed_at - r.started_at))
                       END AS duration_seconds
                FROM workflow_runs r
                LEFT JOIN applications a ON a.id = r.application_id
                LEFT JOIN decisions d ON d.run_id = r.id
                LEFT JOIN submissions s ON s.id = r.submission_id
                {where}
                ORDER BY r.started_at DESC, r.id DESC LIMIT 100"""
        ).fetchall()

    def run_counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            """SELECT CASE
                          WHEN r.status = 'FAILED' THEN 'FAILED'
                          ELSE COALESCE(d.decision, r.status)
                      END AS outcome,
                      COUNT(*) AS total
               FROM workflow_runs r LEFT JOIN decisions d ON d.run_id = r.id
               GROUP BY outcome"""
        ).fetchall()
        return {row["outcome"]: row["total"] for row in rows}

    def dashboard_summary(self) -> dict[str, int]:
        counts = self.run_counts()
        row = self.conn.execute("SELECT COUNT(*) AS total FROM applications").fetchone()
        return {
            "total_applications": int(row["total"]) if row else 0,
            "total_runs": sum(counts.values()),
            "approved": counts.get("APPROVED", 0),
            "pending": counts.get("PENDING", 0),
            "rejected": counts.get("REJECTED", 0),
            "failed": counts.get("FAILED", 0),
        }

    def add_check(
        self, check_id: UUID, run_id: UUID, result: CheckResult,
        *, document_id: UUID | None = None, safe_evidence_excerpt: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO check_results
               (id, run_id, check_code, status, severity, message, submitted_value_masked,
                extracted_value_masked, similarity_score, document_id, page_number, evidence_excerpt)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (run_id, check_code) DO UPDATE SET
                       status = EXCLUDED.status, severity = EXCLUDED.severity,
                       message = EXCLUDED.message,
                       submitted_value_masked = EXCLUDED.submitted_value_masked,
                       extracted_value_masked = EXCLUDED.extracted_value_masked,
                       similarity_score = EXCLUDED.similarity_score,
                       document_id = EXCLUDED.document_id,
                       page_number = EXCLUDED.page_number,
                       evidence_excerpt = EXCLUDED.evidence_excerpt,
                       created_at = now()""",
            (check_id, run_id, result.check_code, result.status.value, result.severity.value,
             result.message, result.submitted_value_masked, result.extracted_value_masked,
             result.similarity_score, document_id, result.evidence.page_number if result.evidence else None,
             safe_evidence_excerpt),
        )

    def save_decision(self, run_id: UUID, result: DecisionResult, *, feedback_cycle: int = 0) -> None:
        self.conn.execute(
            """INSERT INTO decisions (run_id, decision, policy_version, reason_codes, corrective_actions, summary)
               VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id) DO NOTHING""",
            (run_id, result.decision.value, result.policy_version, Jsonb(result.reason_codes),
             Jsonb(result.corrective_actions), result.summary),
        )
        self.conn.execute(
            """UPDATE decisions SET decision = %s, policy_version = %s, reason_codes = %s,
                      corrective_actions = %s, summary = %s, created_at = now()
               WHERE run_id = %s""",
            (result.decision.value, result.policy_version, Jsonb(result.reason_codes),
             Jsonb(result.corrective_actions), result.summary, run_id),
        )
        self.conn.execute(
            """INSERT INTO decision_history
               (run_id, application_id, feedback_cycle, decision, policy_version,
                reason_codes, corrective_actions, summary)
               SELECT %s, application_id, %s, %s, %s, %s, %s, %s
               FROM workflow_runs WHERE id = %s
               ON CONFLICT (run_id, feedback_cycle) DO NOTHING""",
            (run_id, feedback_cycle, result.decision.value, result.policy_version,
             Jsonb(result.reason_codes), Jsonb(result.corrective_actions), result.summary, run_id),
        )

    def save_pending_issues(self, run_id: UUID, application_id: UUID, issues: list[PendingIssue]) -> None:
        for issue in issues:
            self.conn.execute(
                """INSERT INTO pending_issues
                   (id, application_id, run_id, feedback_cycle, issue_type, issue_code,
                    affected_field, related_document_id, reason, required_action,
                    resolution_status, responsible_actor, supporting_evidence)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (id) DO NOTHING""",
                (issue.issue_id, application_id, run_id, issue.feedback_cycle,
                 issue.issue_type.value, issue.issue_code, issue.affected_field,
                 issue.related_document_id, issue.reason, issue.required_action,
                 issue.resolution_status.value, issue.responsible_actor.value,
                 Jsonb([item.model_dump(mode="json") for item in issue.supporting_evidence])),
            )

    def set_waiting(self, run_id: UUID, application_id: UUID, cycle: int, *, reviewer: bool) -> None:
        self.conn.execute(
            """UPDATE workflow_runs SET status = 'WAITING_FEEDBACK', current_stage = 'wait_feedback'
               WHERE id = %s AND status IN ('RUNNING','WAITING_FEEDBACK')""", (run_id,),
        )
        self.conn.execute(
            """UPDATE applications SET status = %s, feedback_cycle = %s, updated_at = now()
               WHERE id = %s""",
            ("WAITING_REVIEWER" if reviewer else "WAITING_VENDOR", cycle, application_id),
        )

    def record_feedback(
        self, run_id: UUID, command: FeedbackCommand, actor: FeedbackActor,
    ) -> bool:
        row = self.conn.execute(
            """INSERT INTO feedback_events
               (id, application_id, run_id, issue_id, expected_cycle, action,
                actor_id, actor_role, safe_payload)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (id) DO NOTHING RETURNING id""",
            (command.feedback_id, actor.application_id, run_id, command.issue_id,
             command.expected_cycle, command.action.value, actor.actor_id, actor.role.value,
             Jsonb({"fields": sorted(command.field_updates),
                    "document_id": str(command.document.document_id) if command.document else None,
                    "reviewer_resolution": command.reviewer_resolution})),
        ).fetchone()
        return row is not None

    def get_feedback(self, feedback_id: UUID) -> dict | None:
        return self.conn.execute(
            "SELECT * FROM feedback_events WHERE id = %s", (feedback_id,),
        ).fetchone()

    def complete_feedback(self, feedback_id: UUID, issue_id: UUID) -> None:
        self.conn.execute(
            "UPDATE feedback_events SET status = 'PROCESSED', processed_at = now() WHERE id = %s",
            (feedback_id,),
        )
        self.conn.execute(
            """UPDATE pending_issues SET resolution_status = 'RESOLVED', resolved_at = now()
               WHERE id = %s""", (issue_id,),
        )

    def update_submission(
        self, submission_id: UUID, form: VendorSubmissionInput, *,
        normalized_legal_name: str, normalized_bank_holder_name: str,
        account_fingerprint: str | None, account_last4: str | None,
    ) -> None:
        self.conn.execute(
            """UPDATE submissions SET legal_name=%s, normalized_legal_name=%s,
                   contact_name=%s, contact_email=%s, contact_phone=%s, gstin=%s, pan=%s,
                   bank_holder_name=%s, normalized_bank_holder_name=%s,
                   account_fingerprint=%s, account_last4=%s, ifsc=%s WHERE id=%s""",
            (form.legal_name, normalized_legal_name, form.contact_name, form.contact_email,
             form.contact_phone, form.gstin, form.pan, form.bank_account_holder_name,
             normalized_bank_holder_name, account_fingerprint, account_last4, form.ifsc,
             submission_id),
        )

    def register_vendor(
        self, vendor_id: UUID, submission_id: UUID, *,
        is_demo: bool = False, demo_session_id: UUID | None = None,
    ) -> UUID:
        row = self.conn.execute(
            """INSERT INTO vendors (id, source_submission_id, legal_name, normalized_legal_name,
                                    gstin, pan, account_fingerprint, account_last4, ifsc,
                                    is_demo, demo_session_id)
               SELECT %s, id, legal_name, normalized_legal_name, gstin, pan, account_fingerprint,
                      account_last4, ifsc, %s, %s FROM submissions WHERE id = %s
               ON CONFLICT (source_submission_id) DO UPDATE SET updated_at = vendors.updated_at
               RETURNING id""",
            (vendor_id, is_demo, demo_session_id, submission_id),
        ).fetchone()
        return row["id"]

    def find_vendors(
        self, *, gstin: str | None = None, pan: str | None = None,
        account_fingerprint: str | None = None, is_demo: bool = False,
        demo_session_id: UUID | None = None,
    ) -> list[dict]:
        if is_demo:
            if demo_session_id is None:
                return []
            return self.conn.execute(
                """SELECT * FROM vendors
                   WHERE is_demo AND demo_session_id = %s
                     AND (gstin = %s OR pan = %s OR account_fingerprint = %s)""",
                (demo_session_id, gstin or None, pan or None, account_fingerprint or None),
            ).fetchall()
        return self.conn.execute(
            """SELECT * FROM vendors
               WHERE NOT is_demo
                 AND (gstin = %s OR pan = %s OR account_fingerprint = %s)""",
            (gstin or None, pan or None, account_fingerprint or None),
        ).fetchall()

    def list_active_blocklist(
        self, *, is_demo: bool = False, demo_session_id: UUID | None = None,
    ) -> list[dict]:
        if is_demo:
            if demo_session_id is None:
                return []
            return self.conn.execute(
                """SELECT match_type, match_value_normalized
                   FROM blocklist_entries
                   WHERE active AND is_demo AND demo_session_id = %s""",
                (demo_session_id,),
            ).fetchall()
        return self.conn.execute(
            "SELECT match_type, match_value_normalized FROM blocklist_entries WHERE active AND NOT is_demo"
        ).fetchall()

    def seed_demo_blocklist(
        self, entry_id: UUID, *, demo_session_id: UUID, scenario_name: str,
        match_type: str, match_value_normalized: str, reason_code: str, reason: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO blocklist_entries
               (id, match_type, match_value_normalized, reason_code, reason, active,
                is_demo, demo_session_id, scenario_name)
               VALUES (%s,%s,%s,%s,%s,true,true,%s,%s)
               ON CONFLICT DO NOTHING""",
            (entry_id, match_type, match_value_normalized, reason_code, reason,
             demo_session_id, scenario_name),
        )

    def add_notification(
        self, notification_id: UUID, run_id: UUID, *, channel: str,
        recipient_masked: str, subject: str, body: str, status: str,
    ) -> UUID:
        row = self.conn.execute(
            """INSERT INTO notifications (id, run_id, channel, recipient_masked, subject, body, status,
                                          delivered_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s = 'DELIVERED' THEN now() END)
               ON CONFLICT (run_id, channel) DO UPDATE SET
                   subject = EXCLUDED.subject, body = EXCLUDED.body, status = EXCLUDED.status,
                   delivered_at = EXCLUDED.delivered_at
               RETURNING id""",
            (notification_id, run_id, channel, recipient_masked, subject, body, status, status),
        ).fetchone()
        return row["id"]

    def get_application_overview(self, application_id: UUID) -> dict | None:
        row = self.conn.execute(
            """SELECT a.id AS application_id, a.thread_id, a.current_run_id, a.feedback_cycle,
                      a.status AS application_status, a.is_demo, a.scenario_key, a.scenario_name,
                      a.demo_session_id, a.created_at, a.updated_at,
                      r.status AS run_status, r.current_stage, r.policy_version,
                      r.error_code, r.started_at, r.completed_at,
                      d.decision, d.summary AS decision_summary, d.reason_codes,
                      d.corrective_actions,
                      s.legal_name, s.pan, s.gstin, s.account_last4
               FROM applications a
               LEFT JOIN workflow_runs r ON r.id = a.current_run_id
               LEFT JOIN decisions d ON d.run_id = r.id
               LEFT JOIN submissions s ON s.application_id = a.id
               WHERE a.id = %s""",
            (application_id,),
        ).fetchone()
        if row is None:
            return None
        overview = dict(row)
        raw_pan = overview.pop("pan", None) or ""
        raw_gstin = overview.pop("gstin", None) or ""
        overview["pan_masked"] = mask_last_four(raw_pan) if raw_pan else None
        overview["gstin_masked"] = mask_last_four(raw_gstin) if raw_gstin else None
        return overview

    def list_application_documents(self, application_id: UUID) -> list[dict]:
        return self.conn.execute(
            """SELECT id, expected_type, classified_type, version, active,
                      extraction_status, classification_confidence, page_count, created_at
               FROM documents
               WHERE application_id = %s
               ORDER BY expected_type, version DESC, id""",
            (application_id,),
        ).fetchall()

    def list_application_checks(self, run_id: UUID) -> list[dict]:
        return self.conn.execute(
            """SELECT check_code, status, severity, message, submitted_value_masked,
                      extracted_value_masked, similarity_score, document_id,
                      page_number, evidence_excerpt
               FROM check_results
               WHERE run_id = %s
               ORDER BY check_code, id""",
            (run_id,),
        ).fetchall()

    def list_open_issues(self, application_id: UUID) -> list[dict]:
        return self.conn.execute(
            """SELECT * FROM pending_issues
               WHERE application_id = %s AND resolution_status IN ('OPEN', 'ESCALATED')
               ORDER BY feedback_cycle, created_at, id""",
            (application_id,),
        ).fetchall()

    def list_recent_applications(self, limit: int = 50) -> list[dict]:
        return self.conn.execute(
            """SELECT a.id AS application_id, a.current_run_id, a.status,
                      a.feedback_cycle, a.is_demo, a.scenario_key, a.scenario_name,
                      a.updated_at, d.decision, s.legal_name
               FROM applications a
               LEFT JOIN workflow_runs r ON r.id = a.current_run_id
               LEFT JOIN decisions d ON d.run_id = r.id
               LEFT JOIN submissions s ON s.application_id = a.id
               ORDER BY a.updated_at DESC, a.id DESC
               LIMIT %s""",
            (limit,),
        ).fetchall()

    def add_chat_message(
        self, message_id: UUID, application_id: UUID, *, actor_id: str,
        role: str, redacted_content: str, tool_name: str | None = None,
        safe_metadata: dict | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO chat_messages
               (id, application_id, actor_id, role, redacted_content, tool_name, safe_metadata)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (id) DO NOTHING""",
            (message_id, application_id, actor_id, role, redacted_content,
             tool_name, Jsonb(safe_metadata or {})),
        )

    def list_chat_messages(self, application_id: UUID, limit: int = 100) -> list[dict]:
        return self.conn.execute(
            """SELECT id, application_id, actor_id, role, redacted_content,
                      tool_name, safe_metadata, created_at
               FROM chat_messages
               WHERE application_id = %s
               ORDER BY created_at ASC, id ASC
               LIMIT %s""",
            (application_id, limit),
        ).fetchall()
