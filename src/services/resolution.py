from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import SecretStr

from src.models.schemas import (
    CheckStatus, DocumentType, FeedbackAction, FeedbackActor, FeedbackCommand,
    IssueEvidence, IssueResolutionStatus, PendingIssue, PendingIssueType,
    ResponsibleActor, RunStatus, Severity,
)
from src.models.state import VendorOnboardingState
from src.services.screening import SCREENING_CHECKS
from src.services.validation import FORM_CHECK
from src.services.verification import DOCUMENT_CHECKS
from src.settings import Policy

_EDITABLE_FIELDS = frozenset({
    "legal_name", "contact_name", "contact_email", "contact_phone", "gstin", "pan",
    "bank_account_holder_name", "bank_account_number", "ifsc",
})
_FIELD_CHECKS = {
    "legal_name": {"LEGAL_NAME_MATCH_PAN", "LEGAL_NAME_MATCH_GST", "BANK_HOLDER_MATCH"},
    "pan": {"PAN_DOC_MATCH", "GST_DOC_MATCH", *SCREENING_CHECKS},
    "gstin": {"GST_DOC_MATCH", *SCREENING_CHECKS},
    "bank_account_holder_name": {"BANK_HOLDER_MATCH"},
    "bank_account_number": {"ACCOUNT_DOC_MATCH", "SHARED_BANK_ACCOUNT"},
    "ifsc": {"IFSC_DOC_MATCH"},
    "contact_name": set(), "contact_email": set(), "contact_phone": set(),
}
_DOCUMENT_CHECKS = {
    DocumentType.PAN_DOCUMENT: {"DOC_TYPE_MATCH_PAN_DOCUMENT", "PAN_DOC_MATCH", "LEGAL_NAME_MATCH_PAN"},
    DocumentType.GST_CERTIFICATE: {"DOC_TYPE_MATCH_GST_CERTIFICATE", "GST_DOC_MATCH", "LEGAL_NAME_MATCH_GST"},
    DocumentType.BANK_PROOF: {
        "DOC_TYPE_MATCH_BANK_PROOF", "BANK_HOLDER_MATCH", "ACCOUNT_DOC_MATCH",
        "IFSC_DOC_MATCH", "SHARED_BANK_ACCOUNT",
    },
}
_ALLOWED_ACTIONS = {
    PendingIssueType.MISSING_DOCUMENT: {
        FeedbackAction.REPLACE_DOCUMENT, FeedbackAction.ADD_SUPPORTING_EVIDENCE,
        FeedbackAction.REQUEST_HUMAN_REVIEW,
    },
    PendingIssueType.MISSING_INFORMATION: {
        FeedbackAction.CORRECT_INFORMATION, FeedbackAction.REQUEST_HUMAN_REVIEW,
    },
    PendingIssueType.FIELD_MISMATCH: {
        FeedbackAction.CORRECT_INFORMATION, FeedbackAction.REPLACE_DOCUMENT,
        FeedbackAction.ADD_SUPPORTING_EVIDENCE, FeedbackAction.REQUEST_HUMAN_REVIEW,
    },
    PendingIssueType.LOW_CONFIDENCE_EXTRACTION: {
        FeedbackAction.REPLACE_DOCUMENT, FeedbackAction.ADD_SUPPORTING_EVIDENCE,
        FeedbackAction.REQUEST_HUMAN_REVIEW,
    },
    PendingIssueType.CONFLICTING_EXTRACTION_EVIDENCE: {
        FeedbackAction.CORRECT_INFORMATION, FeedbackAction.REPLACE_DOCUMENT,
        FeedbackAction.ADD_SUPPORTING_EVIDENCE, FeedbackAction.REQUEST_HUMAN_REVIEW,
    },
    PendingIssueType.SUSPICIOUS_DOCUMENT: {
        FeedbackAction.REQUEST_HUMAN_REVIEW, FeedbackAction.REVIEWER_DECISION,
    },
    PendingIssueType.MANUAL_REVIEWER_REQUIRED: {FeedbackAction.REVIEWER_DECISION},
}


def allowed_feedback_actions(issue_type: PendingIssueType, role: ResponsibleActor) -> list[FeedbackAction]:
    actions = _ALLOWED_ACTIONS[issue_type]
    return sorted(
        (item for item in actions if item != FeedbackAction.REVIEWER_DECISION or role == ResponsibleActor.REVIEWER),
        key=lambda item: item.value,
    )


def _issue_id(state: VendorOnboardingState, code: str, field: str | None, document_id: UUID | None) -> UUID:
    key = f"{state.application_id}:{state.feedback_cycle}:{code}:{field or ''}:{document_id or ''}"
    return uuid5(NAMESPACE_URL, key)


def _classify(code: str, message: str) -> PendingIssueType:
    upper = f"{code} {message}".upper()
    if code.startswith("REQ_") and any(item in upper for item in ("DOCUMENT", "PROOF", "CERTIFICATE")):
        return PendingIssueType.MISSING_DOCUMENT
    if code.startswith("REQ_"):
        return PendingIssueType.MISSING_INFORMATION
    if "CONFLICT" in upper:
        return PendingIssueType.CONFLICTING_EXTRACTION_EVIDENCE
    if "LOW_CONFIDENCE" in upper or "UNKNOWN" in upper or "EVIDENCE" in upper:
        return PendingIssueType.LOW_CONFIDENCE_EXTRACTION
    if "DOC_TYPE" in upper or "MISMATCH" in upper or "MATCH" in upper:
        return PendingIssueType.FIELD_MISMATCH
    if "SUSPICIOUS" in upper or "BLOCKLIST_NAME" in upper:
        return PendingIssueType.SUSPICIOUS_DOCUMENT
    return PendingIssueType.MANUAL_REVIEWER_REQUIRED


def _document_for_code(state: VendorOnboardingState, code: str) -> UUID | None:
    type_name = next((item.value for item in DocumentType if item.value in code), None)
    if type_name:
        return next((doc.document_id for doc in state.documents if doc.expected_type.value == type_name), None)
    prefixes = {
        "PAN_": DocumentType.PAN_DOCUMENT, "GST_": DocumentType.GST_CERTIFICATE,
        "LEGAL_NAME_MATCH_PAN": DocumentType.PAN_DOCUMENT,
        "LEGAL_NAME_MATCH_GST": DocumentType.GST_CERTIFICATE,
        "BANK_": DocumentType.BANK_PROOF, "ACCOUNT_": DocumentType.BANK_PROOF,
        "IFSC_": DocumentType.BANK_PROOF,
    }
    slot = next((value for prefix, value in prefixes.items() if code.startswith(prefix)), None)
    return next((doc.document_id for doc in state.documents if doc.expected_type == slot), None)


_CHECK_TO_FIELD = {
    "ACCOUNT_DOC_MATCH": "bank_account_number",
    "IFSC_DOC_MATCH": "ifsc",
    "BANK_HOLDER_MATCH": "bank_account_holder_name",
    "PAN_DOC_MATCH": "pan",
    "GST_DOC_MATCH": "gstin",
    "LEGAL_NAME_MATCH_PAN": "legal_name",
    "LEGAL_NAME_MATCH_GST": "legal_name",
    "GSTIN_PAN_LINK": "gstin",
}


def plan_pending_issues(state: VendorOnboardingState, policy: Policy) -> list[PendingIssue]:
    issues: dict[tuple[str, str | None, UUID | None], PendingIssue] = {}

    def add(code: str, field: str | None, reason: str, action: str, evidence=None) -> None:
        document_id = _document_for_code(state, code)
        issue_type = _classify(code, reason)
        actor = (
            ResponsibleActor.REVIEWER
            if issue_type in {PendingIssueType.SUSPICIOUS_DOCUMENT, PendingIssueType.MANUAL_REVIEWER_REQUIRED}
            or state.feedback_cycle >= policy.max_feedback_cycles
            else ResponsibleActor.VENDOR
        )
        if state.feedback_cycle >= policy.max_feedback_cycles:
            issue_type = PendingIssueType.MANUAL_REVIEWER_REQUIRED
            action = "An authorized reviewer must inspect the unresolved application."
        key = (code, field, document_id)
        issues[key] = PendingIssue(
            issue_id=_issue_id(state, code, field, document_id), issue_type=issue_type,
            issue_code=code, affected_field=field, related_document_id=document_id,
            reason=reason, required_action=action, responsible_actor=actor,
            supporting_evidence=evidence or [], feedback_cycle=state.feedback_cycle,
        )

    if "__manual_review__" in state.dirty_fields:
        add(
            "MANUAL_REVIEW_REQUESTED", None,
            "The vendor requested review by an authorized onboarding reviewer.",
            "An authorized reviewer must inspect the application and supporting evidence.",
        )
        return list(issues.values())

    for item in state.validation_issues:
        if item.severity in (Severity.PENDING, Severity.BLOCKING):
            add(item.code, item.field, item.message, item.corrective_action or item.message)
    for check in state.check_results:
        if check.check_code == FORM_CHECK or check.status in (CheckStatus.PASS, CheckStatus.NOT_APPLICABLE):
            continue
        evidence = []
        if check.evidence:
            evidence.append(IssueEvidence(
                document_id=_document_for_code(state, check.check_code),
                page_number=check.evidence.page_number, source=check.evidence.source,
                reference_code=check.check_code,
            ))
        add(check.check_code, _CHECK_TO_FIELD.get(check.check_code), check.message, check.message, evidence)
    for extraction in state.extractions:
        for warning in extraction.warnings:
            code, _, field = warning.partition(":")
            if code in {"CONFLICT", "LOW_CONFIDENCE", "VISION_ONLY_UNVERIFIED"}:
                add(warning, field or None, warning.replace("_", " ").title(),
                    "Upload clearer or corrected supporting evidence.")
    return list(issues.values())


def validate_feedback(
    state: VendorOnboardingState, command: FeedbackCommand, actor: FeedbackActor,
) -> PendingIssue:
    if actor.application_id != state.application_id:
        raise ValueError("FEEDBACK_APPLICATION_FORBIDDEN")
    if command.expected_cycle != state.feedback_cycle:
        raise ValueError("FEEDBACK_STALE_CYCLE")
    issue = next((item for item in state.pending_issues if item.issue_id == command.issue_id), None)
    if issue is None or issue.resolution_status not in {
        IssueResolutionStatus.OPEN, IssueResolutionStatus.ESCALATED,
    }:
        raise ValueError("FEEDBACK_ISSUE_NOT_OPEN")
    if actor.role == ResponsibleActor.VENDOR and issue.responsible_actor == ResponsibleActor.REVIEWER:
        raise ValueError("FEEDBACK_ACTOR_FORBIDDEN")
    if command.action == FeedbackAction.REVIEWER_DECISION and actor.role != ResponsibleActor.REVIEWER:
        raise ValueError("FEEDBACK_REVIEWER_REQUIRED")
    if command.action not in _ALLOWED_ACTIONS[issue.issue_type]:
        raise ValueError("FEEDBACK_ACTION_NOT_ALLOWED")
    if command.action == FeedbackAction.CORRECT_INFORMATION:
        if not command.field_updates or set(command.field_updates) - _EDITABLE_FIELDS:
            raise ValueError("FEEDBACK_FIELDS_INVALID")
    if command.action in {FeedbackAction.REPLACE_DOCUMENT, FeedbackAction.ADD_SUPPORTING_EVIDENCE}:
        if command.document is None:
            raise ValueError("FEEDBACK_DOCUMENT_REQUIRED")
    if command.action == FeedbackAction.REVIEWER_DECISION and command.reviewer_resolution is None:
        raise ValueError("FEEDBACK_REVIEWER_RESOLUTION_REQUIRED")
    return issue


def apply_feedback(state: VendorOnboardingState, command: FeedbackCommand) -> dict:
    form = state.input
    documents = list(state.documents)
    dirty_fields: list[str] = []
    dirty_documents: list[UUID] = []
    if command.action == FeedbackAction.CORRECT_INFORMATION:
        updates = dict(command.field_updates)
        if "bank_account_number" in updates:
            updates["bank_account_number"] = SecretStr(updates["bank_account_number"])
        form = form.model_copy(update=updates)
        dirty_fields = sorted(updates)
    elif command.action in {FeedbackAction.REPLACE_DOCUMENT, FeedbackAction.ADD_SUPPORTING_EVIDENCE}:
        replacement = command.document
        if command.action == FeedbackAction.REPLACE_DOCUMENT:
            documents = [doc for doc in documents if doc.expected_type != replacement.expected_type]
        documents.append(replacement)
        dirty_documents = [replacement.document_id]
    elif command.action == FeedbackAction.REQUEST_HUMAN_REVIEW:
        dirty_fields = ["__manual_review__"]
    return {
        "input": form, "documents": documents, "feedback": None,
        "feedback_cycle": state.feedback_cycle + 1,
        "dirty_fields": dirty_fields, "dirty_document_ids": dirty_documents,
        "pending_issues": [], "status": RunStatus.RUNNING, "decision": None,
    }


def affected_check_codes(
    state: VendorOnboardingState, dirty_fields: list[str], dirty_document_ids: list[UUID],
) -> set[str]:
    codes = {FORM_CHECK}
    for field in dirty_fields:
        codes.update(_FIELD_CHECKS.get(field, set()))
    for document_id in dirty_document_ids:
        document = next((item for item in state.documents if item.document_id == document_id), None)
        if document:
            codes.update(_DOCUMENT_CHECKS.get(document.expected_type, set()))
    if dirty_fields or dirty_document_ids:
        codes.update(SCREENING_CHECKS if any(
            item in dirty_fields for item in ("legal_name", "pan", "gstin", "bank_account_number")
        ) else set())
    return codes or (DOCUMENT_CHECKS | SCREENING_CHECKS | {FORM_CHECK})
