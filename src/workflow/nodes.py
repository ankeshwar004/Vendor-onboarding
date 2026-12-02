from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import UUID, uuid4

from psycopg import Connection

from src.database.repository import VendorRepository
from src.models.schemas import CheckStatus, Decision, RunStatus, Severity, ValidationIssue, VendorSubmissionInput
from src.models.state import VendorOnboardingState
from src.services.decision import decide
from src.services.extraction import DocumentExtractor
from src.services.notification import in_app_message
from src.services.resolution import affected_check_codes, apply_feedback, plan_pending_issues
from src.services.screening import SCREENING_CHECKS, screen_vendor
from src.services.validation import (
    normalize_name, normalize_submission, valid_account, valid_pdf_metadata, validate_submission,
)
from src.services.verification import verify_documents
from src.settings import OpenRouterSettings, Policy, Settings
from src.services.storage import DocumentStorage, DocumentStorageError
from src.utils.logger import account_fingerprint


@dataclass
class UploadContext:
    pdfs: dict[UUID, bytes] = field(default_factory=dict, repr=False)


@dataclass
class WorkflowContext:
    storage: DocumentStorage


class WorkflowNodes:
    def __init__(self, settings: Settings, policy: Policy, provider: OpenRouterSettings, extractor: DocumentExtractor):
        self.settings = settings
        self.policy = policy
        self.provider = provider
        self.extractor = extractor

    def initialize(self, state: VendorOnboardingState, conn: Connection, _: WorkflowContext) -> dict:
        form = normalize_submission(state.input or VendorSubmissionInput())
        return {"input": form, "correlation_id": str(state.run_id), "status": RunStatus.RUNNING}

    def validate(self, state: VendorOnboardingState, _: Connection, runtime: WorkflowContext) -> dict:
        check, issues = validate_submission(state.input, state.documents, self.policy)
        counts = Counter(doc.document_id for doc in state.documents)
        already_extracted = {item.document_id for item in state.extractions}
        usable = []
        for doc in state.documents:
            if counts[doc.document_id] != 1 or not valid_pdf_metadata(doc, self.policy):
                continue
            try:
                data = runtime.storage.get(doc.storage_path or "", doc.sha256)
            except DocumentStorageError:
                data = None
            if data is not None and len(data) == doc.byte_size and sha256(data).hexdigest() == doc.sha256:
                if (
                    not state.feedback_cycle
                    or doc.document_id in state.dirty_document_ids
                    or doc.document_id not in already_extracted
                ):
                    usable.append(doc.document_id)
            else:
                issues.append(ValidationIssue(
                    code="UPLOAD_CONTENT_MISMATCH", field=doc.expected_type.value, severity=Severity.PENDING,
                    message="Upload content is missing or does not match its metadata.",
                    corrective_action=f"Re-upload the {doc.expected_type.value} PDF.",
                ))
        if issues and check.status == CheckStatus.PASS:
            check = check.model_copy(update={
                "status": CheckStatus.FAIL, "severity": Severity.PENDING,
                "message": "Correct the upload content.",
            })
        retained = [item for item in state.check_results if item.check_code != "FORM_VALIDATION"]
        return {"validation_issues": issues, "check_results": [check, *retained], "usable_document_ids": usable}

    def extract(self, state: VendorOnboardingState, conn: Connection, runtime: WorkflowContext) -> dict:
        repo = VendorRepository(conn)
        results = [
            self.extractor.extract_document(
                runtime.storage.get(doc.storage_path or "", doc.sha256),
                doc.document_id, doc.expected_type,
            )
            for doc in state.documents if doc.document_id in state.usable_document_ids
        ]
        for result in results:
            repo.save_extraction(state.run_id, result)
        current_ids = {doc.document_id for doc in state.documents}
        dirty_ids = {result.document_id for result in results}
        retained = [
            item for item in state.extractions
            if item.document_id in current_ids and item.document_id not in dirty_ids
        ]
        return {"extractions": [*retained, *results]}

    def verify(self, state: VendorOnboardingState, _: Connection, __: WorkflowContext) -> dict:
        affected = (
            affected_check_codes(state, state.dirty_fields, state.dirty_document_ids)
            if state.feedback_cycle else None
        )
        checks = verify_documents(
            state.input, state.documents, state.extractions, self.policy,
            only_codes=affected,
        )
        replaced = {item.check_code for item in checks}
        retained = [item for item in state.check_results if item.check_code not in replaced]
        return {
            "check_results": [*retained, *checks],
            "last_executed_checks": sorted(replaced),
        }

    def screen(self, state: VendorOnboardingState, conn: Connection, _: WorkflowContext) -> dict:
        affected = affected_check_codes(state, state.dirty_fields, state.dirty_document_ids)
        if state.feedback_cycle and not (affected & SCREENING_CHECKS):
            return {"last_executed_checks": []}
        checks = screen_vendor(
            conn, state.input, self.settings.app_hmac_secret, self.policy,
            is_demo=state.is_demo, demo_session_id=state.demo_session_id,
        )
        replaced = {item.check_code for item in checks}
        return {
            "check_results": [
                *(item for item in state.check_results if item.check_code not in replaced), *checks,
            ],
            "last_executed_checks": sorted(replaced),
        }

    def decide(self, state: VendorOnboardingState, _: Connection, __: WorkflowContext) -> dict:
        return {"decision": decide(state.check_results, state.validation_issues, self.policy)}

    def plan_issues(self, state: VendorOnboardingState, _: Connection, __: WorkflowContext) -> dict:
        return {"pending_issues": plan_pending_issues(state, self.policy)}

    def persist_pending(self, state: VendorOnboardingState, conn: Connection, _: WorkflowContext) -> dict:
        repo = VendorRepository(conn)
        for check in state.check_results:
            repo.add_check(uuid4(), state.run_id, check,
                           safe_evidence_excerpt="[redacted]" if check.evidence else None)
        repo.save_decision(state.run_id, state.decision, feedback_cycle=state.feedback_cycle)
        repo.save_pending_issues(state.run_id, state.application_id, state.pending_issues)
        subject, body = in_app_message(state.decision)
        notification_id = repo.add_notification(
            uuid4(), state.run_id, channel="IN_APP", recipient_masked="[redacted]",
            subject=subject, body=body, status="DELIVERED",
        )
        reviewer = any(
            item.responsible_actor.value == "REVIEWER" for item in state.pending_issues
        )
        repo.set_waiting(state.run_id, state.application_id, state.feedback_cycle, reviewer=reviewer)
        return {"status": RunStatus.WAITING_FEEDBACK, "notification_ids": [notification_id]}

    def apply_feedback(self, state: VendorOnboardingState, conn: Connection, _: WorkflowContext) -> dict:
        update = apply_feedback(state, state.feedback)
        form = normalize_submission(update["input"])
        account = form.bank_account_number.get_secret_value()
        fingerprint = (
            account_fingerprint(account, self.settings.app_hmac_secret)
            if valid_account(account, self.policy) else None
        )
        repo = VendorRepository(conn)
        repo.update_submission(
            state.submission_id, form,
            normalized_legal_name=normalize_name(form.legal_name),
            normalized_bank_holder_name=normalize_name(form.bank_account_holder_name),
            account_fingerprint=fingerprint, account_last4=account[-4:] if fingerprint else None,
        )
        repo.complete_feedback(state.feedback.feedback_id, state.feedback.issue_id)
        conn.execute(
            """UPDATE workflow_runs SET status='RUNNING', completed_at=NULL, error_code=NULL
               WHERE id=%s""", (state.run_id,),
        )
        conn.execute(
            """UPDATE applications SET status='PROCESSING', feedback_cycle=%s, updated_at=now()
               WHERE id=%s""", (update["feedback_cycle"], state.application_id),
        )
        return {**update, "input": form}

    def finalize(self, state: VendorOnboardingState, conn: Connection, _: WorkflowContext) -> dict:
        repo = VendorRepository(conn)
        result = state.decision
        vendor_id = None
        if result.decision == Decision.APPROVED:
            vendor_id = uuid4()
            vendor_id = repo.register_vendor(
                vendor_id, state.submission_id,
                is_demo=state.is_demo, demo_session_id=state.demo_session_id,
            )
        for check in state.check_results:
            repo.add_check(
                uuid4(), state.run_id, check,
                safe_evidence_excerpt="[redacted]" if check.evidence else None,
            )
        repo.save_decision(state.run_id, result, feedback_cycle=state.feedback_cycle)
        subject, body = in_app_message(result)
        notification_id = uuid4()
        notification_id = repo.add_notification(
            notification_id, state.run_id, channel="IN_APP",
            recipient_masked="[redacted]", subject=subject, body=body, status="DELIVERED",
        )
        repo.finish_run(state.run_id, RunStatus.COMPLETED)
        return {"vendor_id": vendor_id, "notification_ids": [notification_id],
                "status": RunStatus.COMPLETED}
