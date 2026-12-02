from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class DocumentType(StrEnum):
    GST_CERTIFICATE = "GST_CERTIFICATE"
    PAN_DOCUMENT = "PAN_DOCUMENT"
    BANK_PROOF = "BANK_PROOF"
    UNKNOWN = "UNKNOWN"


class ExtractionSource(StrEnum):
    NATIVE_TEXT = "native_text"
    OCR = "ocr"
    VISION = "vision"


class EvidenceStatus(StrEnum):
    VERIFIED = "VERIFIED"
    CONFLICT = "CONFLICT"
    MISSING = "MISSING"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    INVALID_FORMAT = "INVALID_FORMAT"
    UNVERIFIED = "UNVERIFIED"


class Decision(StrEnum):
    APPROVED = "APPROVED"
    PENDING = "PENDING"
    REJECTED = "REJECTED"


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    WAITING_FEEDBACK = "WAITING_FEEDBACK"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class PendingIssueType(StrEnum):
    MISSING_DOCUMENT = "MISSING_DOCUMENT"
    MISSING_INFORMATION = "MISSING_INFORMATION"
    FIELD_MISMATCH = "FIELD_MISMATCH"
    LOW_CONFIDENCE_EXTRACTION = "LOW_CONFIDENCE_EXTRACTION"
    CONFLICTING_EXTRACTION_EVIDENCE = "CONFLICTING_EXTRACTION_EVIDENCE"
    SUSPICIOUS_DOCUMENT = "SUSPICIOUS_DOCUMENT"
    MANUAL_REVIEWER_REQUIRED = "MANUAL_REVIEWER_REQUIRED"


class IssueResolutionStatus(StrEnum):
    OPEN = "OPEN"
    SUBMITTED = "SUBMITTED"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"
    SUPERSEDED = "SUPERSEDED"


class ResponsibleActor(StrEnum):
    VENDOR = "VENDOR"
    REVIEWER = "REVIEWER"
    SYSTEM = "SYSTEM"


class FeedbackAction(StrEnum):
    CORRECT_INFORMATION = "CORRECT_INFORMATION"
    REPLACE_DOCUMENT = "REPLACE_DOCUMENT"
    ADD_SUPPORTING_EVIDENCE = "ADD_SUPPORTING_EVIDENCE"
    REQUEST_HUMAN_REVIEW = "REQUEST_HUMAN_REVIEW"
    REVIEWER_DECISION = "REVIEWER_DECISION"


class CheckStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    PENDING = "PENDING"
    BLOCKING = "BLOCKING"


class NotificationChannel(StrEnum):
    IN_APP = "IN_APP"
    SMTP = "SMTP"


class NotificationStatus(StrEnum):
    QUEUED = "QUEUED"
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"


class ChatRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class AssistantActionType(StrEnum):
    NONE = "NONE"
    OPEN_CORRECTION_FORM = "OPEN_CORRECTION_FORM"
    OPEN_DOCUMENT_UPLOAD = "OPEN_DOCUMENT_UPLOAD"
    CONFIRM_FEEDBACK = "CONFIRM_FEEDBACK"
    CONFIRM_REVERIFICATION = "CONFIRM_REVERIFICATION"
    CONFIRM_ESCALATION = "CONFIRM_ESCALATION"


class VendorSubmissionInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    legal_name: str = ""
    contact_name: str = ""
    contact_email: str = ""
    contact_phone: str = ""
    gstin: str = ""
    pan: str = ""
    bank_account_holder_name: str = ""
    bank_account_number: SecretStr = SecretStr("")
    ifsc: str = ""


class UploadedDocument(BaseModel):
    document_id: UUID
    expected_type: DocumentType
    original_filename: str
    mime_type: str
    byte_size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    storage_path: str | None = None
    version: int = Field(default=1, ge=1)


class SourceEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_number: int = Field(ge=1, strict=True)
    excerpt: str = Field(max_length=240)
    source: ExtractionSource | None = None
    bbox: tuple[float, float, float, float] | None = None


class ExtractedValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str | None = Field(max_length=250)
    confidence: float = Field(ge=0, le=1, strict=True)
    evidence: SourceEvidence | None


class FieldCandidate(BaseModel):
    """One observed field value with immutable extraction provenance."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    field_name: str
    value: str | None = Field(default=None, max_length=250)
    confidence: float = Field(ge=0, le=1, strict=True)
    source: ExtractionSource
    page_number: int = Field(ge=1, strict=True)
    evidence_excerpt: str | None = Field(default=None, max_length=240)
    bbox: tuple[float, float, float, float] | None = None
    ocr_confidence: float | None = Field(default=None, ge=0, le=1)
    model_id: str | None = None
    prompt_version: str | None = None


class CommonExtractionResult(BaseModel):
    """Provider-neutral extraction output retained before deterministic fusion."""

    document_id: UUID
    classified_type: DocumentType
    classification_confidence: float = Field(ge=0, le=1, strict=True)
    candidates: list[FieldCandidate] = Field(default_factory=list)
    field_statuses: dict[str, EvidenceStatus] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list, max_length=50)
    status: Literal["complete", "partial", "unavailable"]


class DocumentExtractionFields(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    classified_type: DocumentType
    classification_confidence: float = Field(ge=0, le=1, strict=True)
    legal_name: ExtractedValue | None = None
    pan: ExtractedValue | None = None
    gstin: ExtractedValue | None = None
    account_holder_name: ExtractedValue | None = None
    account_number: ExtractedValue | None = None
    ifsc: ExtractedValue | None = None


class DocumentExtraction(DocumentExtractionFields):
    document_id: UUID
    warnings: list[str] = Field(default_factory=list, max_length=20)
    candidates: list[FieldCandidate] = Field(default_factory=list, repr=False)
    field_statuses: dict[str, EvidenceStatus] = Field(default_factory=dict)
    extraction_methods: list[str] = Field(default_factory=list)
    page_sources: dict[int, str] = Field(default_factory=dict)


class ValidationIssue(BaseModel):
    code: str
    severity: Severity
    message: str
    field: str | None = None
    corrective_action: str | None = None


class IssueEvidence(BaseModel):
    document_id: UUID | None = None
    page_number: int | None = Field(default=None, ge=1)
    source: ExtractionSource | None = None
    reference_code: str | None = None


class PendingIssue(BaseModel):
    issue_id: UUID
    issue_type: PendingIssueType
    issue_code: str
    affected_field: str | None = None
    related_document_id: UUID | None = None
    reason: str
    required_action: str
    resolution_status: IssueResolutionStatus = IssueResolutionStatus.OPEN
    responsible_actor: ResponsibleActor = ResponsibleActor.VENDOR
    supporting_evidence: list[IssueEvidence] = Field(default_factory=list)
    feedback_cycle: int = Field(default=0, ge=0)


class FeedbackCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    feedback_id: UUID
    issue_id: UUID
    expected_cycle: int = Field(ge=0)
    action: FeedbackAction
    field_updates: dict[str, str] = Field(default_factory=dict)
    document: UploadedDocument | None = None
    reviewer_resolution: Literal["CONFIRM_EVIDENCE", "REQUEST_CORRECTION"] | None = None
    rationale: str = Field(default="", max_length=500)


class FeedbackActor(BaseModel):
    actor_id: str = Field(min_length=1, max_length=100)
    role: ResponsibleActor
    application_id: UUID


class CheckResult(BaseModel):
    check_code: str
    status: CheckStatus
    severity: Severity
    message: str
    submitted_value_masked: str | None = None
    extracted_value_masked: str | None = None
    similarity_score: float | None = Field(default=None, ge=0, le=100)
    evidence: SourceEvidence | None = None


class DecisionResult(BaseModel):
    decision: Decision
    policy_version: str
    reason_codes: list[str]
    summary: str
    corrective_actions: list[str]


class PendingAssistantAction(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    action_id: UUID
    action_type: AssistantActionType
    application_id: UUID
    issue_id: UUID | None = None
    expected_cycle: int = Field(default=0, ge=0)
    field_name: str | None = None
    document_type: DocumentType | None = None
    feedback_action: FeedbackAction | None = None
    rationale: str = Field(default="", max_length=500)
    summary: str = Field(max_length=500)
    requires_confirmation: bool = True


class ChatMessageRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    message_id: UUID
    application_id: UUID
    actor_id: str = Field(min_length=1, max_length=100)
    role: ChatRole
    redacted_content: str
    tool_name: str | None = None
    safe_metadata: dict = Field(default_factory=dict)


class AssistantTurnResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    application_id: UUID
    reply: str
    pending_action: PendingAssistantAction | None = None
    tool_names_used: list[str] = Field(default_factory=list)
    resumed_run_status: RunStatus | None = None
    resumed_decision: Decision | None = None
