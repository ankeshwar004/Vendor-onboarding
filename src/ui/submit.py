from hashlib import sha256
from uuid import uuid4

import streamlit as st

from src.models.schemas import DocumentType, UploadedDocument, VendorSubmissionInput
from src.models.state import WorkflowSubmission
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
}


def render_submission(graph, provider_configured: bool):
    st.header("New vendor submission")
    st.write("Enter the vendor details and attach machine-readable PDFs.")
    if not provider_configured:
        st.warning("Document extraction is unavailable. Submissions that need document evidence will require review.")
    with st.form("vendor_submission", clear_on_submit=True):
        st.subheader("Business and contact")
        left, right = st.columns(2)
        contacts = {
            "legal_name": left.text_input("Registered legal name"),
            "contact_name": right.text_input("Contact name"),
            "contact_email": left.text_input("Contact email"),
            "contact_phone": right.text_input("Contact phone"),
            "gstin": left.text_input("GSTIN"),
            "pan": right.text_input("PAN"),
        }
        st.subheader("Bank details")
        left, right = st.columns(2)
        bank = {
            "bank_account_holder_name": left.text_input("Account holder name"),
            "bank_account_number": right.text_input("Account number", type="password"),
            "ifsc": left.text_input("IFSC"),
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
    progress = st.status("Running verification", expanded=True)

    def show_stage(stage: str, failed: bool) -> None:
        label = _STAGE_LABELS.get(stage, stage)
        progress.write(f"Failed · {label}" if failed else f"Completed · {label}")

    result = run_submission(graph, payload, UploadContext(pdfs), on_stage=show_stage)
    if result.status == "COMPLETED":
        progress.update(label="Verification complete", state="complete", expanded=False)
    else:
        progress.update(label="Verification interrupted", state="error", expanded=True)
    return result
