from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from src.models.schemas import (
    CheckResult, DecisionResult, DocumentExtraction, FeedbackCommand, PendingIssue,
    RunStatus, UploadedDocument, ValidationIssue, VendorSubmissionInput,
)


class WorkflowSubmission(BaseModel):
    application_id: UUID = Field(default_factory=uuid4)
    thread_id: UUID = Field(default_factory=uuid4)
    run_id: UUID = Field(default_factory=uuid4)
    submission_id: UUID = Field(default_factory=uuid4)
    input: VendorSubmissionInput | None = Field(
        default=None, repr=False, description="Vendor form data for this run."
    )
    documents: list[UploadedDocument] = Field(
        default_factory=list, description="Metadata for the uploaded supporting documents."
    )
    is_demo: bool = Field(default=False, description="Whether this submission came from a demo scenario.")
    scenario_key: str | None = Field(default=None, description="Stable scenario identifier for demo runs.")
    scenario_name: str | None = Field(default=None, description="Human-readable demo scenario name.")
    demo_session_id: UUID | None = Field(default=None, description="Isolated demo session identifier.")


class VendorOnboardingState(WorkflowSubmission):
    correlation_id: str | None = Field(
        default=None, description="Identifier used to correlate workflow events and logs."
    )
    status: RunStatus | None = Field(default=None, description="Execution status of the run.")
    current_stage: str | None = Field(default=None, description="Most recent workflow stage.")
    error_code: str | None = Field(default=None, description="Safe code for a terminal execution error.")
    usable_document_ids: list[UUID] = Field(
        default_factory=list, description="Uploads with valid metadata and matching supplied bytes."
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
    pending_issues: list[PendingIssue] = Field(default_factory=list)
    feedback: FeedbackCommand | None = Field(default=None, repr=False)
    feedback_cycle: int = Field(default=0, ge=0)
    dirty_fields: list[str] = Field(default_factory=list)
    dirty_document_ids: list[UUID] = Field(default_factory=list)
    last_executed_checks: list[str] = Field(default_factory=list)
