from uuid import uuid4

import pytest

from src.models.schemas import DocumentExtraction, ExtractedValue, SourceEvidence, UploadedDocument, VendorSubmissionInput
from src.services.decision import decide
from src.services.screening import evaluate_screening, screen_vendor
from src.services.validation import REQUIRED_DOCUMENTS, validate_submission
from src.services.verification import name_similarity, verify_documents
from src.settings import load_policy
from src.utils.logger import account_fingerprint
from pydantic import SecretStr


@pytest.fixture
def submission():
    form = VendorSubmissionInput(
        legal_name="Example Pvt. Ltd.", contact_name="Demo",
        contact_email="demo@example.com", contact_phone="+91 9876543210",
        pan="ABCDE1234F", gstin="27ABCDE1234F1Z5", ifsc="ABCD0123A56",
        bank_account_holder_name="Example Private Limited", bank_account_number="000-123456",
    )
    documents = [
        UploadedDocument(
            document_id=uuid4(), expected_type=slot, original_filename="demo.pdf",
            mime_type="application/pdf", byte_size=100, sha256=str(index) * 64,
        )
        for index, slot in enumerate(REQUIRED_DOCUMENTS)
    ]
    values = [
        {"gstin": form.gstin, "legal_name": "Example Private Limited"},
        {"pan": form.pan, "legal_name": form.legal_name},
        {"account_holder_name": form.bank_account_holder_name, "account_number": "000123456", "ifsc": form.ifsc},
    ]
    extractions = [
        DocumentExtraction(
            document_id=doc.document_id, classified_type=doc.expected_type,
            classification_confidence=0.8,
            **{
                key: ExtractedValue(value=value, confidence=0.8, evidence=SourceEvidence(page_number=1, excerpt=value))
                for key, value in fields.items()
            },
        )
        for doc, fields in zip(documents, values, strict=True)
    ]
    return form, documents, extractions


def evaluate(submission, vendors=(), blocklist=()):
    form, documents, extractions = submission
    policy = load_policy()
    form_check, issues = validate_submission(form, documents, policy)
    checks = [
        form_check, *verify_documents(form, documents, extractions, policy),
        *evaluate_screening(form, "fingerprint", vendors, blocklist, policy),
    ]
    return decide(checks, issues, policy), checks


def test_happy_path_and_abbreviation(submission):
    result, checks = evaluate(submission)
    assert result.decision == "APPROVED"
    assert name_similarity("Example Pvt. Ltd.", "Example Private Limited") == 100
    assert "000123456" not in repr(checks)
    assert "ABCDE1234F" not in repr(checks)


@pytest.mark.parametrize(("field", "update", "code"), [
    ("classification", {"classified_type": "BANK_PROOF"}, "DOC_TYPE_MATCH_PAN_DOCUMENT"),
    ("pan", {"evidence": None}, "PAN_DOC_MATCH"),
    ("pan", {"confidence": 0.799}, "PAN_DOC_MATCH"),
    ("pan", {"evidence": SourceEvidence(page_number=1, excerpt="Unrelated content")}, "PAN_DOC_MATCH"),
])
def test_incomplete_or_wrong_document_is_pending(submission, field, update, code):
    form, documents, extractions = submission
    pan_doc = extractions[1]
    if field != "classification":
        update = {field: getattr(pan_doc, field).model_copy(update=update)}
    extractions[1] = DocumentExtraction.model_validate({**dict(pan_doc), **update})
    result, _ = evaluate((form, documents, extractions))
    assert result.decision == "PENDING"
    assert code in result.reason_codes


def test_bank_ownership_mismatch(submission):
    _, _, extractions = submission
    extractions[2].account_holder_name = ExtractedValue(
        value="Unrelated Industries", confidence=1,
        evidence=SourceEvidence(page_number=1, excerpt="Unrelated Industries"),
    )
    result, _ = evaluate(submission)
    assert result.decision == "PENDING"
    assert "BANK_HOLDER_MATCH" in result.reason_codes


def test_name_score_boundary(submission):
    form, documents, extractions = submission
    name = "Example Private Limit"
    extractions[0].legal_name = ExtractedValue(
        value=name, confidence=1, evidence=SourceEvidence(page_number=1, excerpt=name),
    )
    score = name_similarity(form.legal_name, name)
    assert 0 < score < 100
    for threshold, expected in ((score, "PASS"), (score + 0.01, "FAIL")):
        policy = load_policy().model_copy(update={"name_match_threshold": threshold})
        checks = verify_documents(form, documents, extractions, policy)
        assert next(c for c in checks if c.check_code == "LEGAL_NAME_MATCH_GST").status == expected


def test_screening_duplicate_and_shared_account(submission):
    form, _, _ = submission
    vendors = [
        {"gstin": form.gstin, "pan": form.pan, "account_fingerprint": "fingerprint"},
        {"gstin": "other", "pan": form.pan, "account_fingerprint": "fingerprint"},
    ]
    result, _ = evaluate(submission, vendors=vendors)
    assert result.decision == "PENDING"
    assert {"DUPLICATE_GSTIN", "DUPLICATE_PAN", "SHARED_BANK_ACCOUNT"} <= set(result.reason_codes)


def test_exact_blocklist_hit_overrides_pending(submission):
    form, documents, _ = submission
    blocklist = [{"match_type": "PAN", "match_value_normalized": form.pan}]
    result, _ = evaluate((form, documents, []), blocklist=blocklist)
    assert result.decision == "REJECTED"
    assert "BLOCKLIST_IDENTIFIER_MATCH" in result.reason_codes


def test_name_only_hit_is_pending(submission):
    blocklist = [{"match_type": "LEGAL_NAME", "match_value_normalized": "Example Private Limited"}]
    result, _ = evaluate(submission, blocklist=blocklist)
    assert result.decision == "PENDING"
    assert "BLOCKLIST_NAME_REVIEW" in result.reason_codes


def test_screening_queries_use_normalized_identifiers_and_fingerprint(submission, monkeypatch):
    form, _, _ = submission
    secret = SecretStr("synthetic-key")
    form.pan = form.pan.lower()
    conn = object()

    def find_vendors(self, **keys):
        assert self.conn is conn
        assert keys == {
            "pan": "ABCDE1234F", "gstin": form.gstin,
            "account_fingerprint": account_fingerprint("000123456", secret),
        }
        return []

    monkeypatch.setattr("src.services.screening.VendorRepository.find_vendors", find_vendors)
    monkeypatch.setattr("src.services.screening.VendorRepository.list_active_blocklist", lambda self: [])
    assert all(check.status == "PASS" for check in screen_vendor(conn, form, secret, load_policy()))


def test_engine_fails_closed_on_omitted_check_or_evidence(submission):
    _, checks = evaluate(submission)
    policy = load_policy()
    assert decide([], [], policy).decision == "PENDING"
    for index, check in enumerate(checks):
        assert decide(checks[:index] + checks[index + 1:], [], policy).decision == "PENDING"
        if check.evidence:
            replacement = check.model_copy(update={"evidence": None})
            assert decide(checks[:index] + [replacement] + checks[index + 1:], [], policy).decision == "PENDING"
