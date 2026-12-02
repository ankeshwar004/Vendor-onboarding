from collections.abc import Callable, Sequence

from rapidfuzz.fuzz import token_sort_ratio

from src.models.schemas import (
    CheckResult, CheckStatus, DocumentExtraction, DocumentType, ExtractedValue,
    Severity, SourceEvidence, UploadedDocument, VendorSubmissionInput,
)
from src.services.validation import (
    REQUIRED_DOCUMENTS, normalize_account, normalize_identifier, normalize_name,
    valid_account, valid_gstin, valid_ifsc, valid_pan,
)
from src.settings import Policy
from src.utils.logger import mask_last_four

_FIELDS = {
    DocumentType.PAN_DOCUMENT: (("pan", "PAN_DOC_MATCH"), ("legal_name", "LEGAL_NAME_MATCH_PAN")),
    DocumentType.GST_CERTIFICATE: (("gstin", "GST_DOC_MATCH"), ("legal_name", "LEGAL_NAME_MATCH_GST")),
    DocumentType.BANK_PROOF: (
        ("account_holder_name", "BANK_HOLDER_MATCH"),
        ("account_number", "ACCOUNT_DOC_MATCH"),
        ("ifsc", "IFSC_DOC_MATCH"),
    ),
}
EVIDENCE_CHECKS = frozenset(code for fields in _FIELDS.values() for _, code in fields)
DOCUMENT_CHECKS = EVIDENCE_CHECKS | {
    f"DOC_TYPE_MATCH_{slot.value}" for slot in REQUIRED_DOCUMENTS
}


def name_similarity(left: str, right: str) -> float:
    left, right = normalize_name(left), normalize_name(right)
    return token_sort_ratio(left, right) if left and right else 0.0


def _result(code: str, status: CheckStatus, message: str, **details: object) -> CheckResult:
    return CheckResult(
        check_code=code, status=status, message=message,
        severity=Severity.INFO if status == CheckStatus.PASS else Severity.PENDING,
        **details,
    )


def _compare(
    code: str, value: ExtractedValue | None, expected: tuple[str, ...],
    normalizer: Callable[[str], str], valid: Callable[[str], bool],
    policy: Policy, *, is_name: bool = False,
) -> CheckResult:
    if value is None or value.value is None or value.evidence is None:
        return _result(code, CheckStatus.UNKNOWN, "Provide the missing document evidence.")
    actual = normalizer(value.value)
    if (
        not actual or not valid(actual)
        or value.confidence < policy.extraction_confidence_threshold
        or actual not in normalizer(value.evidence.excerpt)
        or any(not normalizer(item) for item in expected)
    ):
        return _result(code, CheckStatus.UNKNOWN, "Provide clear evidence for the required field.")

    if is_name:
        score = min(name_similarity(item, actual) for item in expected)
        matches = score >= policy.name_match_threshold
    else:
        score = None
        matches = all(normalizer(item) == actual for item in expected)
    return _result(
        code, CheckStatus.PASS if matches else CheckStatus.FAIL,
        "Document field matches." if matches else "Correct the conflicting form or document field.",
        similarity_score=score,
        submitted_value_masked=" / ".join(mask_last_four(item) for item in expected),
        extracted_value_masked=mask_last_four(value.value),
        evidence=SourceEvidence(page_number=value.evidence.page_number, excerpt="[redacted]"),
    )


def verify_documents(
    form: VendorSubmissionInput, documents: Sequence[UploadedDocument],
    extractions: Sequence[DocumentExtraction], policy: Policy,
    *, only_codes: set[str] | None = None,
) -> list[CheckResult]:
    """Verify each upload slot using extraction associated with its document ID."""
    comparisons = {
        "pan": ((form.pan,), normalize_identifier, valid_pan, False),
        "gstin": ((form.gstin,), normalize_identifier, valid_gstin, False),
        "ifsc": ((form.ifsc,), normalize_identifier, valid_ifsc, False),
        "legal_name": ((form.legal_name,), normalize_name, bool, True),
        "account_holder_name": (
            (form.legal_name, form.bank_account_holder_name), normalize_name, bool, True,
        ),
        "account_number": (
            (form.bank_account_number.get_secret_value(),), normalize_account,
            lambda value: valid_account(value, policy), False,
        ),
    }
    results = []
    for slot in REQUIRED_DOCUMENTS:
        uploads = [doc for doc in documents if doc.expected_type == slot]
        candidates = [
            item for item in extractions
            if len(uploads) == 1 and item.document_id == uploads[0].document_id
        ]
        extraction = candidates[0] if len(candidates) == 1 else None
        code = f"DOC_TYPE_MATCH_{slot.value}"
        if (
            extraction is None or extraction.classified_type == DocumentType.UNKNOWN
            or extraction.classification_confidence < policy.extraction_confidence_threshold
        ):
            results.append(_result(code, CheckStatus.UNKNOWN, f"Provide a readable {slot.value} PDF."))
            continue
        if extraction.classified_type != slot:
            results.append(_result(code, CheckStatus.FAIL, f"Replace the upload with a {slot.value} PDF."))
            continue
        results.append(_result(code, CheckStatus.PASS, "Document type matches the upload slot."))
        for field, check_code in _FIELDS[slot]:
            expected, normalizer, valid, is_name = comparisons[field]
            results.append(_compare(
                check_code, getattr(extraction, field), expected, normalizer, valid,
                policy, is_name=is_name,
            ))
    return [item for item in results if only_codes is None or item.check_code in only_codes]
