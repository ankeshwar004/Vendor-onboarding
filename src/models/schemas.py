from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class DocumentType(StrEnum):
    GST_CERTIFICATE = "GST_CERTIFICATE"
    PAN_DOCUMENT = "PAN_DOCUMENT"
    BANK_PROOF = "BANK_PROOF"
    UNKNOWN = "UNKNOWN"


class Decision(StrEnum):
    APPROVED = "APPROVED"
    PENDING = "PENDING"
    REJECTED = "REJECTED"


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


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


class SourceEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_number: int = Field(ge=1, strict=True)
    excerpt: str = Field(max_length=240)


class ExtractedValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str | None = Field(max_length=250)
    confidence: float = Field(ge=0, le=1, strict=True)
    evidence: SourceEvidence | None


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


class ValidationIssue(BaseModel):
    code: str
    severity: Severity
    message: str
    field: str | None = None
    corrective_action: str | None = None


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
