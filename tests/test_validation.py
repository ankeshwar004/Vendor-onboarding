import pytest

from src.models.schemas import VendorSubmissionInput
from src.services.validation import (
    normalize_name, normalize_phone, valid_account, valid_gstin, valid_ifsc,
    valid_pan, validate_submission,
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


def test_name_and_phone_normalization():
    assert normalize_name("  Example Pvt. Ltd. ") == "EXAMPLE PRIVATE LIMITED"
    assert normalize_phone("+91 (98765) 43210") == "9876543210"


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
