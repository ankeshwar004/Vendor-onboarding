from collections.abc import Mapping, Sequence

from psycopg import Connection
from pydantic import SecretStr

from src.database.repository import VendorRepository
from src.models.schemas import CheckResult, CheckStatus, Severity, VendorSubmissionInput
from src.services.validation import normalize_account, normalize_identifier, valid_account, valid_gstin, valid_pan
from src.services.verification import name_similarity
from src.settings import Policy
from src.utils.logger import account_fingerprint

BLOCKING_CODE = "BLOCKLIST_IDENTIFIER_MATCH"
_RULES = (
    ("DUPLICATE_GSTIN", "Review the existing vendor record for this GSTIN."),
    ("DUPLICATE_PAN", "Review the existing vendor record for this PAN."),
    ("SHARED_BANK_ACCOUNT", "Review bank ownership for the shared account."),
    (BLOCKING_CODE, "The tax identifier matches an active internal blocklist entry. Contact onboarding to request a review."),
    ("BLOCKLIST_NAME_REVIEW", "Review the possible internal blocklist name match."),
)
SCREENING_CHECKS = frozenset(code for code, _ in _RULES)


def evaluate_screening(
    form: VendorSubmissionInput, fingerprint: str | None,
    vendors: Sequence[Mapping], active_blocklist: Sequence[Mapping], policy: Policy,
) -> list[CheckResult]:
    gstin = normalize_identifier(form.gstin) if valid_gstin(form.gstin) else ""
    pan = normalize_identifier(form.pan) if valid_pan(form.pan) else ""
    matches = set()
    for vendor in vendors:
        same_gstin = bool(gstin and vendor["gstin"] == gstin)
        if same_gstin:
            matches.add("DUPLICATE_GSTIN")
        if not same_gstin and pan and vendor["pan"] == pan:
            matches.add("DUPLICATE_PAN")
        if not same_gstin and fingerprint and vendor["account_fingerprint"] == fingerprint:
            matches.add("SHARED_BANK_ACCOUNT")

    identifiers = {"PAN": pan, "GSTIN": gstin}
    for entry in active_blocklist:
        kind, value = entry["match_type"], entry["match_value_normalized"]
        if kind == "LEGAL_NAME":
            if name_similarity(form.legal_name, value) >= policy.name_match_threshold:
                matches.add("BLOCKLIST_NAME_REVIEW")
        elif identifiers.get(kind) and identifiers[kind] == normalize_identifier(value):
            matches.add(BLOCKING_CODE)

    return [
        CheckResult(
            check_code=code,
            status=CheckStatus.FAIL if code in matches else CheckStatus.PASS,
            severity=(
                Severity.INFO if code not in matches else
                Severity.BLOCKING if code == BLOCKING_CODE else Severity.PENDING
            ),
            message=message if code in matches else "No internal match found.",
        )
        for code, message in _RULES
    ]


def screen_vendor(
    conn: Connection, form: VendorSubmissionInput, secret: SecretStr, policy: Policy,
    *, is_demo: bool = False, demo_session_id=None,
) -> list[CheckResult]:
    account = normalize_account(form.bank_account_number.get_secret_value())
    fingerprint = account_fingerprint(account, secret) if valid_account(account, policy) else None
    repo = VendorRepository(conn)
    if is_demo:
        vendors = repo.find_vendors(
            gstin=normalize_identifier(form.gstin) if valid_gstin(form.gstin) else None,
            pan=normalize_identifier(form.pan) if valid_pan(form.pan) else None,
            account_fingerprint=fingerprint,
            is_demo=True,
            demo_session_id=demo_session_id,
        )
        blocklist = repo.list_active_blocklist(is_demo=True, demo_session_id=demo_session_id)
    else:
        vendors = repo.find_vendors(
            gstin=normalize_identifier(form.gstin) if valid_gstin(form.gstin) else None,
            pan=normalize_identifier(form.pan) if valid_pan(form.pan) else None,
            account_fingerprint=fingerprint,
        )
        blocklist = repo.list_active_blocklist()
    return evaluate_screening(form, fingerprint, vendors, blocklist, policy)
