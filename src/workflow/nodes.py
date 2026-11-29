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
from src.services.screening import screen_vendor
from src.services.validation import normalize_name, normalize_submission, valid_account, valid_pdf_metadata, validate_submission
from src.services.verification import verify_documents
from src.settings import OpenRouterSettings, Policy, Settings
from src.utils.logger import account_fingerprint


@dataclass
class UploadContext:
    pdfs: dict[UUID, bytes] = field(default_factory=dict, repr=False)


class WorkflowNodes:
    def __init__(self, settings: Settings, policy: Policy, provider: OpenRouterSettings, extractor: DocumentExtractor):
        self.settings = settings
        self.policy = policy
        self.provider = provider
        self.extractor = extractor

    def initialize(self, state: VendorOnboardingState, conn: Connection, _: UploadContext) -> dict:
        repo = VendorRepository(conn)
        run_id, submission_id = uuid4(), uuid4()
        form = normalize_submission(state.input or VendorSubmissionInput())
        account = form.bank_account_number.get_secret_value()
        fingerprint = (
            account_fingerprint(account, self.settings.app_hmac_secret)
            if valid_account(account, self.policy) else None
        )
        repo.create_submission(
            submission_id, legal_name=form.legal_name,
            normalized_legal_name=normalize_name(form.legal_name),
            contact_name=form.contact_name, contact_email=form.contact_email,
            contact_phone=form.contact_phone, gstin=form.gstin, pan=form.pan,
            bank_holder_name=form.bank_account_holder_name,
            normalized_bank_holder_name=normalize_name(form.bank_account_holder_name),
            account_fingerprint=fingerprint, account_last4=account[-4:] if fingerprint else None,
            ifsc=form.ifsc,
        )
        stored = set()
        for doc in state.documents:
            if doc.document_id not in stored:
                repo.add_document(submission_id, doc)
                stored.add(doc.document_id)
        repo.create_run(run_id, submission_id, graph_version="1",
                        policy_version=self.policy.version, llm_model=self.provider.model.strip() or None)
        return {"input": form, "run_id": run_id, "submission_id": submission_id,
                "correlation_id": str(run_id), "status": RunStatus.RUNNING}

    def validate(self, state: VendorOnboardingState, _: Connection, uploads: UploadContext) -> dict:
        check, issues = validate_submission(state.input, state.documents, self.policy)
        counts = Counter(doc.document_id for doc in state.documents)
        usable = []
        for doc in state.documents:
            if counts[doc.document_id] != 1 or not valid_pdf_metadata(doc, self.policy):
                continue
            data = uploads.pdfs.get(doc.document_id)
            if data is not None and len(data) == doc.byte_size and sha256(data).hexdigest() == doc.sha256:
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
        return {"validation_issues": issues, "check_results": [check], "usable_document_ids": usable}

    def extract(self, state: VendorOnboardingState, conn: Connection, uploads: UploadContext) -> dict:
        repo = VendorRepository(conn)
        results = [
            self.extractor.extract_document(uploads.pdfs[doc.document_id], doc.document_id, doc.expected_type)
            for doc in state.documents if doc.document_id in state.usable_document_ids
        ]
        for result in results:
            repo.save_extraction(state.run_id, result)
        return {"extractions": results}

    def verify(self, state: VendorOnboardingState, _: Connection, __: UploadContext) -> dict:
        checks = verify_documents(state.input, state.documents, state.extractions, self.policy)
        return {"check_results": [*state.check_results, *checks], "extractions": []}

    def screen(self, state: VendorOnboardingState, conn: Connection, _: UploadContext) -> dict:
        checks = screen_vendor(conn, state.input, self.settings.app_hmac_secret, self.policy)
        return {"check_results": [*state.check_results, *checks]}

    def decide(self, state: VendorOnboardingState, _: Connection, __: UploadContext) -> dict:
        return {"decision": decide(state.check_results, state.validation_issues, self.policy)}

    def finalize(self, state: VendorOnboardingState, conn: Connection, _: UploadContext) -> dict:
        repo = VendorRepository(conn)
        result = state.decision
        vendor_id = None
        if result.decision == Decision.APPROVED:
            vendor_id = uuid4()
            repo.register_vendor(vendor_id, state.submission_id)
        for check in state.check_results:
            repo.add_check(
                uuid4(), state.run_id, check,
                safe_evidence_excerpt="[redacted]" if check.evidence else None,
            )
        repo.save_decision(state.run_id, result)
        subject, body = in_app_message(result)
        notification_id = uuid4()
        repo.add_notification(
            notification_id, state.run_id, channel="IN_APP",
            recipient_masked="[redacted]", subject=subject, body=body, status="DELIVERED",
        )
        repo.finish_run(state.run_id, RunStatus.COMPLETED)
        return {"vendor_id": vendor_id, "notification_ids": [notification_id],
                "status": RunStatus.COMPLETED}
