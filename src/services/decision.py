from collections.abc import Sequence

from src.models.schemas import CheckResult, CheckStatus, Decision, DecisionResult, Severity, ValidationIssue
from src.services.screening import BLOCKING_CODE, SCREENING_CHECKS
from src.services.validation import FORM_CHECK
from src.services.verification import DOCUMENT_CHECKS, EVIDENCE_CHECKS
from src.settings import Policy

MANDATORY_CHECKS = DOCUMENT_CHECKS | SCREENING_CHECKS | {FORM_CHECK}


def decide(
    checks: Sequence[CheckResult], issues: Sequence[ValidationIssue], policy: Policy,
) -> DecisionResult:
    reasons = set()
    actions = set()
    passed = set()
    blocked = False
    for check in checks:
        code = check.check_code

        if code == BLOCKING_CODE and check.status == CheckStatus.FAIL and check.severity == Severity.BLOCKING:
            blocked = True
        evidence_ok = code not in EVIDENCE_CHECKS or (
            check.evidence is not None and bool(check.evidence.excerpt.strip())
        )
        if check.status == CheckStatus.PASS and evidence_ok and check.severity in (Severity.INFO, Severity.WARNING):
            passed.add(code)
        elif check.status != CheckStatus.NOT_APPLICABLE or code in MANDATORY_CHECKS:
            reasons.add(code)
            # Validation issues below already carry field-specific fixes.
            if code != FORM_CHECK:
                actions.add(check.message if check.status != CheckStatus.PASS else "Review the missing or unresolved evidence.")

    for issue in issues:
        if issue.severity in (Severity.PENDING, Severity.BLOCKING):
            reasons.add(issue.code)
            if issue.corrective_action:
                actions.add(issue.corrective_action)

    if MANDATORY_CHECKS - passed:
        reasons.add("INCOMPLETE_VERIFICATION")
        if not actions:
            actions.add("Complete all required verification checks.")

    if blocked:
        outcome, summary = Decision.REJECTED, "An internal blocking policy applies."
    elif reasons:
        outcome, summary = Decision.PENDING, "Submission requires correction or review."
    else:
        outcome, summary = Decision.APPROVED, "All mandatory checks passed."
        reasons.add("ALL_MANDATORY_CHECKS_PASSED")
    return DecisionResult(
        decision=outcome, policy_version=policy.version, summary=summary,
        reason_codes=sorted(reasons), corrective_actions=sorted(actions),
    )
