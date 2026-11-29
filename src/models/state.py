from uuid import UUID

from pydantic import BaseModel, Field

from src.models.schemas import (
    CheckResult, DecisionResult, DocumentExtraction, UploadedDocument,
    ValidationIssue, VendorSubmissionInput,
)


class VendorOnboardingState(BaseModel):
    run_id: UUID | None = Field(
        default=None, description="Unique identifier for this workflow run."
    )
    submission_id: UUID | None = Field(
        default=None, description="Identifier of the persisted vendor submission."
    )
    correlation_id: str | None = Field(
        default=None, description="Identifier used to correlate workflow events and logs."
    )
    input: VendorSubmissionInput | None = Field(
        default=None, repr=False, description="Vendor form data for this run."
    )
    documents: list[UploadedDocument] = Field(
        default_factory=list, description="Metadata for the uploaded supporting documents."
    )
    pdf_texts: dict[UUID, dict[int, str]] = Field(
        default_factory=dict, repr=False, description="Extracted PDF text indexed by document ID and page number."
    )
    extractions: list[DocumentExtraction] = Field(
        default_factory=list, repr=False, description="Structured fields and evidence extracted from supporting documents."
    )
    validation_issues: list[ValidationIssue] = Field(
        default_factory=list, description="Issues found during submission validation."
    )
    check_results: list[CheckResult] = Field(
        default_factory=list, description="Results of deterministic verification and screening checks."
    )
    decision: DecisionResult | None = Field(
        default=None, description="Final onboarding decision and its supporting reasons."
    )
    vendor_id: UUID | None = Field(
        default=None, description="Identifier of the vendor record created after approval."
    )
    notification_ids: list[UUID] = Field(
        default_factory=list, description="Identifiers of persisted notifications for this run."
    )
