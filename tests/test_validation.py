from hashlib import sha256
from uuid import uuid4

import pytest

from src.models.schemas import DocumentType, UploadedDocument, VendorSubmissionInput
from src.services.validation import (
    normalize_name, normalize_phone, valid_account, valid_gstin, valid_ifsc,
    valid_pan, valid_pdf_metadata, valid_phone, validate_submission,
)
from src.settings import load_policy


@pytest.mark.parametrize(("validator", "valid", "invalid"), [
    (valid_pan, " abcde1234 f ", "ABC1234F"),
    (valid_gstin, "27abcde1234f1z5", "27ABCDE1234F0Z5"),
    (valid_ifsc, " abcd0123a56 ", "ABCD1123A56"),
])
def test_identifier_format(validator, valid, invalid):
    assert validator(valid)
    assert not validator(invalid)


def test_account_length_and_allowed_separators():
    policy = load_policy()
    assert valid_account("000-123 456", policy)
    assert valid_account("1" * 18, policy)
    for invalid in ("1" * 8, "1" * 19, "000/123456", "00012345９"):
        assert not valid_account(invalid, policy)


@pytest.mark.parametrize(("value", "expected"), [
    ("0" * 9, True), ("1" * 18, True), ("1" * 8, False), ("1" * 19, False),
    ("000-123 456", True), ("000/123456", False), ("१२३४५६७८९", False),
    ("1234_56789", False),
])
def test_account_boundaries_ascii_digits_and_separators(value, expected):
    assert valid_account(value, load_policy()) is expected


def test_name_and_phone_normalization():
    assert normalize_name("  Example Pvt. Ltd. ") == "EXAMPLE PRIVATE LIMITED"
    assert normalize_phone("+91 (98765) 43210") == "9876543210"


@pytest.mark.parametrize("value", [
    "9876543210", "6123456789", "+91 98765 43210", "+91-(98765)-43210", "(87654) 32109",
])
def test_valid_indian_mobile_numbers(value):
    assert valid_phone(value)


@pytest.mark.parametrize("value", [
    "", "1234", "5876543210", "987654321", "98765432100", "+92 9876543210",
    "0091 9876543210", "98765A3210", "９８７６５４３２１０", "+91/9876543210",
])
def test_invalid_indian_mobile_numbers(value):
    assert not valid_phone(value)


@pytest.mark.parametrize(("field", "required_code", "format_code"), [
    ("contact_phone", "REQ_CONTACT_PHONE", "PHONE_FORMAT"),
    ("pan", "REQ_PAN", "PAN_FORMAT"),
    ("gstin", "REQ_GSTIN", "GSTIN_FORMAT"),
    ("ifsc", "REQ_IFSC", "IFSC_FORMAT"),
    ("contact_email", "REQ_CONTACT_EMAIL", "EMAIL_FORMAT"),
    ("bank_account_number", "REQ_BANK_ACCOUNT_NUMBER", "ACCOUNT_FORMAT"),
])
def test_blank_fields_have_required_not_format_errors(field, required_code, format_code):
    form = VendorSubmissionInput(**{field: ""})
    _, issues = validate_submission(form, [], load_policy())
    codes = {issue.code for issue in issues}
    assert required_code in codes
    assert format_code not in codes


@pytest.mark.parametrize(("field", "value", "format_code"), [
    ("contact_phone", "1234", "PHONE_FORMAT"),
    ("pan", "ABC123", "PAN_FORMAT"),
    ("gstin", "27ABC", "GSTIN_FORMAT"),
    ("ifsc", "BAD", "IFSC_FORMAT"),
    ("contact_email", "not-an-email", "EMAIL_FORMAT"),
    ("bank_account_number", "1234", "ACCOUNT_FORMAT"),
])
def test_non_empty_malformed_fields_have_format_errors(field, value, format_code):
    form = VendorSubmissionInput(**{field: value})
    _, issues = validate_submission(form, [], load_policy())
    assert format_code in {issue.code for issue in issues}


@pytest.mark.parametrize(("filename", "mime_type"), [
    ("scan.jpg", "image/jpeg"), ("scan.png", "image/png"),
    ("document.pdf", "application/octet-stream"),
])
def test_unsupported_upload_metadata_is_rejected(filename, mime_type):
    data = b"synthetic"
    document = UploadedDocument(
        document_id=uuid4(), expected_type=DocumentType.PAN_DOCUMENT,
        original_filename=filename, mime_type=mime_type, byte_size=len(data),
        sha256=sha256(data).hexdigest(),
    )
    assert not valid_pdf_metadata(document, load_policy())


def test_validation_collects_issues_and_checks_embedded_pan():
    form = VendorSubmissionInput(
        pan="abcde1234f", gstin="27AAAAA1234A1Z5", ifsc="bad",
        contact_email="invalid", contact_phone="1",
    )
    check, issues = validate_submission(form, [], load_policy())
    assert check.status == "FAIL"
    assert {
        "GSTIN_PAN_LINK", "IFSC_FORMAT", "EMAIL_FORMAT", "PHONE_FORMAT",
        "REQ_LEGAL_NAME", "REQ_BANK_ACCOUNT_NUMBER", "REQ_BANK_PROOF",
    } <= {issue.code for issue in issues}
