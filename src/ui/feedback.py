import hmac
from hashlib import sha256
from uuid import UUID, uuid4

import streamlit as st

from src.models.schemas import (
    DocumentType, FeedbackAction, FeedbackActor, FeedbackCommand, ResponsibleActor,
    UploadedDocument,
)
from src.workflow.graph import submit_feedback
from src.workflow.nodes import UploadContext
from src.services.resolution import allowed_feedback_actions
from src.models.schemas import PendingIssueType

_FIELDS = (
    "legal_name", "contact_name", "contact_email", "contact_phone", "gstin", "pan",
    "bank_account_holder_name", "bank_account_number", "ifsc",
)


def render_feedback(runtime, report) -> None:
    open_issues = [
        item for item in report.get("pending_issues", [])
        if item["resolution_status"] in {"OPEN", "ESCALATED"}
    ]
    if report["run"]["status"] != "WAITING_FEEDBACK" or not open_issues:
        return
    st.subheader("Resolve pending application")
    issue_by_id = {item["id"]: item for item in open_issues}
    issue_id = st.selectbox(
        "Pending issue", list(issue_by_id),
        format_func=lambda value: f"{issue_by_id[value]['issue_type']} · {issue_by_id[value]['issue_code']}",
    )
    issue = issue_by_id[issue_id]
    st.caption(issue["reason"])
    role = st.radio("Feedback actor", ["Vendor", "Reviewer"], horizontal=True)
    reviewer_password = ""
    if role == "Reviewer":
        reviewer_password = st.text_input("Reviewer access password", type="password")
    actor_role = ResponsibleActor.REVIEWER if role == "Reviewer" else ResponsibleActor.VENDOR
    action_options = allowed_feedback_actions(PendingIssueType(issue["issue_type"]), actor_role)
    if not action_options:
        st.info("This issue requires an authorized reviewer.")
        return
    action = st.selectbox("Action", action_options, format_func=lambda item: item.value.replace("_", " ").title())
    field_updates = {}
    document = None
    pdfs = {}
    reviewer_resolution = None
    if action == FeedbackAction.CORRECT_INFORMATION:
        field = st.selectbox("Field to correct", _FIELDS, index=_FIELDS.index(issue["affected_field"])
                             if issue["affected_field"] in _FIELDS else 0)
        value = st.text_input("Corrected value", type="password" if field == "bank_account_number" else "default")
        if value:
            field_updates[field] = value
    elif action in {FeedbackAction.REPLACE_DOCUMENT, FeedbackAction.ADD_SUPPORTING_EVIDENCE}:
        slot = st.selectbox("Document type", list(DocumentType)[:-1], format_func=lambda item: item.value)
        upload = st.file_uploader("PDF evidence", type=["pdf"], key="feedback_pdf")
        if upload:
            data = upload.getvalue()
            document_id = uuid4()
            pdfs[document_id] = data
            document = UploadedDocument(
                document_id=document_id, expected_type=slot, original_filename=upload.name,
                mime_type=upload.type, byte_size=len(data), sha256=sha256(data).hexdigest(),
            )
    elif action == FeedbackAction.REVIEWER_DECISION:
        reviewer_resolution = st.selectbox(
            "Reviewer resolution", ["CONFIRM_EVIDENCE", "REQUEST_CORRECTION"],
        )
    rationale = st.text_area("Rationale", max_chars=500)
    if not st.button("Submit structured feedback", type="primary"):
        return
    if actor_role == ResponsibleActor.REVIEWER:
        expected = runtime.settings.reviewer_access_password
        if not expected or not hmac.compare_digest(reviewer_password, expected.get_secret_value()):
            st.error("Reviewer authorization failed.")
            return
    command = FeedbackCommand(
        feedback_id=uuid4(), issue_id=UUID(str(issue_id)), expected_cycle=issue["feedback_cycle"],
        action=action, field_updates=field_updates, document=document,
        reviewer_resolution=reviewer_resolution, rationale=rationale,
    )
    actor = FeedbackActor(
        actor_id="streamlit-reviewer" if actor_role == ResponsibleActor.REVIEWER else "streamlit-vendor",
        role=actor_role, application_id=report["run"]["application_id"],
    )
    try:
        result = submit_feedback(runtime, actor.application_id, command, actor, UploadContext(pdfs))
    except ValueError as exc:
        st.error(f"Feedback was not accepted: {exc}")
        return
    st.session_state["latest_run_id"] = result.run_id
    if st.session_state.get("demo_latest_run_id") == report["run"]["id"]:
        st.session_state["demo_latest_run_id"] = result.run_id
    st.success("Feedback accepted and verification resumed.")
    st.rerun()
