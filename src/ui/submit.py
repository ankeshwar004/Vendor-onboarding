from hashlib import sha256
from uuid import uuid4

import streamlit as st

from src.models.schemas import DocumentType, UploadedDocument, VendorSubmissionInput
from src.models.state import WorkflowSubmission
from src.services.validation import validate_submission
from src.settings import Policy
from src.workflow.graph import run_submission
from src.workflow.nodes import UploadContext

_SLOTS = {
    DocumentType.GST_CERTIFICATE: "GST registration certificate",
    DocumentType.PAN_DOCUMENT: "PAN document",
    DocumentType.BANK_PROOF: "Bank account ownership proof",
}
_STAGE_LABELS = {
    "initialize": "Save submission",
    "validate": "Validate form and uploads",
    "extract": "Read and classify PDFs",
    "verify": "Compare form and document evidence",
    "screen": "Screen internal vendor records",
    "decide": "Apply decision policy",
    "approved": "Register vendor and deliver notification",
    "pending": "Save review decision and deliver notification",
    "rejected": "Save rejection and deliver notification",
    "plan_issues": "Create structured pending issues",
    "persist_pending": "Save pending state",
    "apply_feedback": "Apply structured feedback",
}
SUBMISSION_WIDGET_KEYS = (
    "legal_name", "contact_name", "contact_email", "contact_phone", "gstin", "pan",
    "bank_account_holder_name", "bank_account_number", "ifsc",
)


def _render_validation_issues(issues) -> None:
    st.error("Please correct the highlighted submission details before verification.")
    seen = set()
    for issue in issues:
        item = (issue.field, issue.message)
        if item in seen:
            continue
        seen.add(item)
        label = (issue.field or "submission").replace("_", " ").title()
        st.markdown(f"- **{label}:** {issue.message}")


def render_submission(graph, provider_configured: bool, policy: Policy):
    st.header("New vendor submission")
    st.write("Enter the vendor details and attach text-based or scanned PDFs.")
    if not provider_configured:
        st.warning("Document extraction is unavailable. Submissions that need document evidence will require review.")
    with st.form("vendor_submission", clear_on_submit=False):
        st.subheader("Business and contact")
        left, right = st.columns(2)
        contacts = {
            "legal_name": left.text_input("Registered legal name", key="legal_name"),
            "contact_name": right.text_input("Contact name", key="contact_name"),
            "contact_email": left.text_input("Contact email", key="contact_email"),
            "contact_phone": right.text_input(
                "Contact phone", key="contact_phone", help="10-digit Indian mobile number; +91 is optional.",
            ),
            "gstin": left.text_input("GSTIN", key="gstin"),
            "pan": right.text_input("PAN", key="pan"),
        }
        st.subheader("Bank details")
        left, right = st.columns(2)
        bank = {
            "bank_account_holder_name": left.text_input("Account holder name", key="bank_account_holder_name"),
            "bank_account_number": right.text_input(
                "Account number", type="password", key="bank_account_number",
                help="9–18 digits; spaces and hyphens are allowed.",
            ),
            "ifsc": left.text_input("IFSC", key="ifsc"),
        }
        st.subheader("Supporting documents")
        uploads = {slot: st.file_uploader(label, type=["pdf"], key=slot.value) for slot, label in _SLOTS.items()}
        submitted = st.form_submit_button("Run verification", type="primary")

    if not submitted:
        return None

    documents, pdfs = [], {}
    for slot, upload in uploads.items():
        if upload is None:
            continue
        data = upload.getvalue()
        document_id = uuid4()
        pdfs[document_id] = data
        documents.append(UploadedDocument(
            document_id=document_id, expected_type=slot, original_filename=upload.name,
            mime_type=upload.type, byte_size=len(data), sha256=sha256(data).hexdigest(),
        ))
    payload = WorkflowSubmission(input=VendorSubmissionInput(**contacts, **bank), documents=documents)
    _, issues = validate_submission(payload.input, payload.documents, policy)
    if issues:
        _render_validation_issues(issues)
        return None
    progress = st.status("Running verification", expanded=True)

    def show_stage(stage: str, failed: bool) -> None:
        label = _STAGE_LABELS.get(stage, stage)
        progress.write(f"Failed · {label}" if failed else f"Completed · {label}")

    result = run_submission(graph, payload, UploadContext(pdfs), on_stage=show_stage)
    if result.status == "COMPLETED":
        progress.update(label="Verification complete", state="complete", expanded=False)
    elif result.status == "WAITING_FEEDBACK":
        progress.update(label="Verification paused for feedback", state="complete", expanded=False)
    else:
        progress.update(label="Verification interrupted", state="error", expanded=True)
    return result
