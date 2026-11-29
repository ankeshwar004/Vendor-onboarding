from typing import TypedDict
from uuid import UUID

from src.models.schemas import (
    CheckResult, DecisionResult, DocumentExtraction, UploadedDocument,
    ValidationIssue, VendorSubmissionInput,
)


class VendorOnboardingState(TypedDict, total=False):
    run_id: UUID
    submission_id: UUID
    correlation_id: str
    input: VendorSubmissionInput
    documents: list[UploadedDocument]
    pdf_texts: dict[UUID, dict[int, str]]
    extractions: list[DocumentExtraction]
    validation_issues: list[ValidationIssue]
    check_results: list[CheckResult]
    decision: DecisionResult
    vendor_id: UUID
    notification_ids: list[UUID]
