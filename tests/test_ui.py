from src.models.schemas import Severity, ValidationIssue
from src.ui.submit import _render_validation_issues


def test_ui_renders_specific_field_validation_errors(monkeypatch):
    errors = []
    details = []
    monkeypatch.setattr("src.ui.submit.st.error", errors.append)
    monkeypatch.setattr("src.ui.submit.st.markdown", details.append)
    issues = [
        ValidationIssue(
            code="PHONE_FORMAT", field="contact_phone", severity=Severity.PENDING,
            message="Correct the contact phone format.",
            corrective_action="Correct the contact phone format.",
        ),
        ValidationIssue(
            code="EMAIL_FORMAT", field="contact_email", severity=Severity.PENDING,
            message="Provide a valid contact email.",
            corrective_action="Provide a valid contact email.",
        ),
    ]

    _render_validation_issues(issues)

    assert errors == ["Please correct the highlighted submission details before verification."]
    assert details == [
        "- **Contact Phone:** Correct the contact phone format.",
        "- **Contact Email:** Provide a valid contact email.",
    ]
