import re
from collections import Counter
from collections.abc import Sequence

from pydantic import EmailStr, SecretStr, TypeAdapter, ValidationError

from src.models.schemas import (
    CheckResult, CheckStatus, DocumentType, Severity, UploadedDocument, ValidationIssue,
    VendorSubmissionInput,
)
from src.settings import Policy

REQUIRED_DOCUMENTS = (DocumentType.GST_CERTIFICATE, DocumentType.PAN_DOCUMENT, DocumentType.BANK_PROOF)
FORM_CHECK = "FORM_VALIDATION"
_EMAIL = TypeAdapter(EmailStr)
_PAN = r"[A-Z]{5}[0-9]{4}[A-Z]"
_GSTIN = rf"[0-9]{{2}}{_PAN}[1-9A-Z]Z[0-9A-Z]"
_IFSC = r"[A-Z]{4}0[A-Z0-9]{6}"


def normalize_identifier(value: str) -> str:
    return "".join(value.split()).upper()


def normalize_account(value: str) -> str:
    return value.replace(" ", "").replace("-", "")


def normalize_name(value: str) -> str:
    aliases = {"PVT": "PRIVATE", "LTD": "LIMITED"}
    words = re.findall(r"[^\W_]+", value.upper())
    return " ".join(aliases.get(word, word) for word in words)


def normalize_phone(value: str) -> str:
    return re.sub(r"[ ()-]", "", value).removeprefix("+91")


def valid_phone(value: str) -> bool:
    return re.fullmatch(r"[6-9][0-9]{9}", normalize_phone(value)) is not None


def valid_pan(value: str) -> bool:
    return re.fullmatch(_PAN, normalize_identifier(value)) is not None


def valid_gstin(value: str) -> bool:
    return re.fullmatch(_GSTIN, normalize_identifier(value)) is not None


def valid_ifsc(value: str) -> bool:
    return re.fullmatch(_IFSC, normalize_identifier(value)) is not None


def valid_account(value: str, policy: Policy) -> bool:
    return re.fullmatch(
        rf"[0-9]{{{policy.account_min_digits},{policy.account_max_digits}}}",
        normalize_account(value),
    ) is not None


def normalize_submission(form: VendorSubmissionInput) -> VendorSubmissionInput:
    return form.model_copy(update={
        "legal_name": form.legal_name.strip(),
        "contact_name": form.contact_name.strip(),
        "contact_email": form.contact_email.strip(),
        "contact_phone": normalize_phone(form.contact_phone),
        "pan": normalize_identifier(form.pan),
        "gstin": normalize_identifier(form.gstin),
        "ifsc": normalize_identifier(form.ifsc),
        "bank_account_holder_name": form.bank_account_holder_name.strip(),
        "bank_account_number": SecretStr(normalize_account(form.bank_account_number.get_secret_value())),
    })


def valid_pdf_metadata(doc: UploadedDocument, policy: Policy) -> bool:
    return (
        doc.expected_type in REQUIRED_DOCUMENTS
        and doc.original_filename.lower().endswith(".pdf")
        and doc.mime_type.lower() == "application/pdf"
        and 0 < doc.byte_size <= policy.max_pdf_bytes
    )


def validate_submission(
    form: VendorSubmissionInput, documents: Sequence[UploadedDocument], policy: Policy,
) -> tuple[CheckResult, list[ValidationIssue]]:
    form = normalize_submission(form)
    issues: list[ValidationIssue] = []

    def issue(code: str, field: str, action: str) -> None:
        issues.append(ValidationIssue(
            code=code, field=field, severity=Severity.PENDING, message=action,
            corrective_action=action,
        ))

    account = form.bank_account_number.get_secret_value()
    fields = (
        ("legal_name", normalize_name(form.legal_name)), ("contact_name", form.contact_name),
        ("contact_email", form.contact_email), ("contact_phone", form.contact_phone),
        ("pan", form.pan), ("gstin", form.gstin), ("ifsc", form.ifsc),
        ("bank_account_holder_name", normalize_name(form.bank_account_holder_name)),
        ("bank_account_number", account),
    )
    for field, value in fields:
        if not value.strip():
            issue(f"REQ_{field.upper()}", field, f"Provide {field.replace('_', ' ')}.")

    for field, value, valid, code in (
        ("pan", form.pan, valid_pan(form.pan), "PAN_FORMAT"),
        ("gstin", form.gstin, valid_gstin(form.gstin), "GSTIN_FORMAT"),
        ("ifsc", form.ifsc, valid_ifsc(form.ifsc), "IFSC_FORMAT"),
        ("bank_account_number", account, valid_account(account, policy), "ACCOUNT_FORMAT"),
        ("contact_phone", form.contact_phone, valid_phone(form.contact_phone), "PHONE_FORMAT"),
    ):
        if value.strip() and not valid:
            issue(code, field, f"Correct the {field.replace('_', ' ')} format.")
    if form.contact_email:
        try:
            _EMAIL.validate_python(form.contact_email)
        except ValidationError:
            issue("EMAIL_FORMAT", "contact_email", "Provide a valid contact email.")
    if valid_pan(form.pan) and valid_gstin(form.gstin) and form.gstin[2:12] != form.pan:
        issue("GSTIN_PAN_LINK", "gstin", "Provide the PAN corresponding to the GSTIN.")

    slots = Counter(doc.expected_type for doc in documents)
    ids = Counter(doc.document_id for doc in documents)
    for slot in REQUIRED_DOCUMENTS:
        if slots[slot] == 0:
            issue(f"REQ_{slot.value}", slot.value, f"Upload the missing {slot.value} PDF.")
        elif slots[slot] > 1:
            issue(f"REQ_{slot.value}", slot.value, f"Keep only one {slot.value} PDF.")
    for doc in documents:
        if ids[doc.document_id] != 1 or not valid_pdf_metadata(doc, policy):
            issue("PDF_FILE", doc.expected_type.value, "Upload a separate PDF within the size limit.")

    return CheckResult(
        check_code=FORM_CHECK, status=CheckStatus.FAIL if issues else CheckStatus.PASS,
        severity=Severity.PENDING if issues else Severity.INFO,
        message=f"{len(issues)} submission item(s) need attention." if issues else "Submission metadata and fields are valid.",
    ), issues
