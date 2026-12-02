from hashlib import sha256
from uuid import UUID, uuid4

import streamlit as st

from src.database.repository import VendorRepository
from src.models.schemas import (
    AssistantActionType, ChatRole, DocumentType, FeedbackAction, FeedbackActor,
    PendingAssistantAction, ResponsibleActor, UploadedDocument,
)
from src.services.assistant import AssistantService, issue_document_slot
from src.services.demo import (
    DemoScenario, get_demo_scenario, load_convenience_replacement_bytes,
)
from src.services.resolution import _EDITABLE_FIELDS
from src.services.validation import REQUIRED_DOCUMENTS
from src.workflow.assistant import run_assistant_turn
from src.workflow.nodes import UploadContext

_ALL_FIELDS = tuple(sorted(_EDITABLE_FIELDS))


def _action_key(application_id: UUID) -> str:
    return f"assistant_pending_action_{application_id}"


def _select_application(
    applications: list[dict], default_run_id: UUID | None, preferred_app_id: UUID | None = None,
) -> UUID | None:
    if not applications:
        st.info("Submit a vendor application first to open the onboarding assistant.")
        return None
    by_id = {row["application_id"]: row for row in applications}
    default_app = preferred_app_id if preferred_app_id in by_id else next(
        (row["application_id"] for row in applications if default_run_id and row["current_run_id"] == default_run_id),
        applications[0]["application_id"],
    )
    app_ids = list(by_id)
    selected = st.selectbox(
        "Application",
        app_ids,
        index=app_ids.index(default_app),
        format_func=lambda app_id: (
            f"{'[Demo] ' if by_id[app_id].get('is_demo') else ''}"
            f"{by_id[app_id]['legal_name'] or 'Vendor'} · "
            f"{by_id[app_id]['decision'] or by_id[app_id]['status']} · {app_id}"
        ),
    )
    return selected


def _render_status_and_issues(status: dict, issues: dict, docs: dict) -> None:
    cols = st.columns(4)
    cols[0].metric("Application status", status["application_status"])
    cols[1].metric("Decision", status["decision"] or "Pending evaluation")
    cols[2].metric("Feedback cycle", f"{status['feedback_cycle']} / {status['max_feedback_cycles']}")
    cols[3].metric("Open issues", issues["open_issue_count"])
    st.caption(
        f"Masked identifiers · PAN {status['pan_masked'] or 'N/A'} · "
        f"GSTIN {status['gstin_masked'] or 'N/A'} · "
        f"Account ****{status['account_last4'] or 'N/A'}"
    )
    st.caption(status["verification_boundary"])
    if issues["issues"]:
        with st.expander("Open pending issues", expanded=True):
            st.dataframe([{
                "Code": item["issue_code"],
                "Type": item["issue_type"],
                "Actor": item["responsible_actor"],
                "Required action": item["required_action"],
            } for item in issues["issues"]], hide_index=True)
    if docs["documents"]:
        with st.expander("Document status", expanded=False):
            st.dataframe([{
                "Slot": doc["expected_type"],
                "Detected": doc["classified_type"] or "Pending",
                "Version": doc["version"],
                "Active": doc["active"],
                "Status": doc["extraction_status"] or "Pending",
            } for doc in docs["documents"]], hide_index=True)


def _render_pending_action(
    service: AssistantService, application_id: UUID, action: PendingAssistantAction,
    scenario: DemoScenario | None = None,
) -> None:
    with st.container(border=True):
        st.markdown(f"**Pending assistant action:** {action.summary}")
        if action.action_type == AssistantActionType.OPEN_CORRECTION_FORM:
            prefill_value = ""
            prefill_rationale = action.rationale
            if (
                scenario is not None
                and scenario.convenience_correction is not None
                and scenario.convenience_correction.field_name == (action.field_name or scenario.convenience_correction.field_name)
            ):
                fix = scenario.convenience_correction
                if st.checkbox(f"Pre-fill demo correction: {fix.label}", key=f"demo_prefill_{action.action_id}"):
                    prefill_value = fix.value
                    prefill_rationale = fix.rationale
            with st.form(f"assistant_correction_{action.action_id}"):
                field_name = st.selectbox(
                    "Field to correct",
                    _ALL_FIELDS,
                    index=_ALL_FIELDS.index(action.field_name) if action.field_name in _ALL_FIELDS else 0,
                )
                value = st.text_input(
                    "Corrected value (entered securely, not sent to chat)",
                    value=prefill_value,
                    type="password" if field_name == "bank_account_number" else "default",
                )
                rationale = st.text_input("Rationale", value=prefill_rationale, max_chars=500)
                col_submit, col_cancel = st.columns(2)
                submitted = col_submit.form_submit_button("Confirm and submit correction", type="primary")
                cancelled = col_cancel.form_submit_button("Cancel")
            if cancelled:
                st.session_state.pop(_action_key(application_id), None)
                st.rerun()
            if submitted:
                if not value.strip():
                    st.error("Enter a corrected value before submitting.")
                    return
                try:
                    result = service.submit_feedback(
                        application_id,
                        action.issue_id,
                        FeedbackAction.CORRECT_INFORMATION,
                        action.expected_cycle,
                        confirmed=True,
                        rationale=rationale,
                        field_updates={field_name: value},
                    )
                except (ValueError, PermissionError) as exc:
                    st.error(f"Correction was not accepted: {exc}")
                    return
                service.record_message(
                    ChatRole.ASSISTANT,
                    (
                        f"Submitted secure correction for '{field_name}'. "
                        f"Run status: {result['run_status']}, decision: {result['decision'] or 'N/A'}."
                    ),
                )
                st.session_state.pop(_action_key(application_id), None)
                st.success(f"Verification updated: {result['decision'] or result['run_status']}.")
                st.rerun()
            return

        if action.action_type == AssistantActionType.OPEN_DOCUMENT_UPLOAD:
            slot = st.selectbox(
                "Document slot",
                REQUIRED_DOCUMENTS,
                index=REQUIRED_DOCUMENTS.index(action.document_type)
                if action.document_type in REQUIRED_DOCUMENTS else 0,
                format_func=lambda item: item.value,
                key=f"assistant_doc_slot_{action.action_id}",
            )
            upload = st.file_uploader(
                "Upload replacement PDF", type=["pdf"], key=f"assistant_doc_upload_{action.action_id}",
            )
            rationale = st.text_input(
                "Rationale", value=action.rationale, max_chars=500,
                key=f"assistant_doc_rationale_{action.action_id}",
            )
            col_upload, col_cancel = st.columns(2)
            if col_cancel.button("Cancel", key=f"assistant_doc_cancel_{action.action_id}"):
                st.session_state.pop(_action_key(application_id), None)
                st.rerun()
            if col_upload.button("Confirm and upload document", type="primary", key=f"assistant_doc_submit_{action.action_id}"):
                if upload is None:
                    st.error("Choose a PDF file to upload.")
                    return
                data = upload.getvalue()
                doc_id = uuid4()
                document = UploadedDocument(
                    document_id=doc_id,
                    expected_type=slot,
                    original_filename=upload.name,
                    mime_type=upload.type,
                    byte_size=len(data),
                    sha256=sha256(data).hexdigest(),
                )
                try:
                    result = service.submit_feedback(
                        application_id,
                        action.issue_id,
                        FeedbackAction.REPLACE_DOCUMENT,
                        action.expected_cycle,
                        confirmed=True,
                        rationale=rationale,
                        document=document,
                        uploads=UploadContext({doc_id: data}),
                    )
                except (ValueError, PermissionError) as exc:
                    st.error(f"Document upload was not accepted: {exc}")
                    return
                service.record_message(
                    ChatRole.ASSISTANT,
                    (
                        f"Uploaded replacement {slot.value} document. "
                        f"Run status: {result['run_status']}, decision: {result['decision'] or 'N/A'}."
                    ),
                )
                st.session_state.pop(_action_key(application_id), None)
                st.success(f"Verification updated: {result['decision'] or result['run_status']}.")
                st.rerun()
            if scenario is not None and scenario.convenience_replacement_document is not None:
                demo_doc = scenario.convenience_replacement_document
                if st.button(
                    f"Submit demo replacement: {demo_doc.label}",
                    key=f"assistant_demo_doc_submit_{action.action_id}",
                ):
                    loaded = load_convenience_replacement_bytes(scenario)
                    if loaded is not None:
                        document, data = loaded
                        try:
                            result = service.submit_feedback(
                                application_id,
                                action.issue_id,
                                FeedbackAction.REPLACE_DOCUMENT,
                                action.expected_cycle,
                                confirmed=True,
                                rationale=demo_doc.rationale,
                                document=document,
                                uploads=UploadContext({document.document_id: data}),
                            )
                        except (ValueError, PermissionError) as exc:
                            st.error(f"Document upload was not accepted: {exc}")
                            return
                        service.record_message(
                            ChatRole.ASSISTANT,
                            (
                                f"Uploaded replacement {demo_doc.document_type.value} document. "
                                f"Run status: {result['run_status']}, decision: {result['decision'] or 'N/A'}."
                            ),
                        )
                        st.session_state.pop(_action_key(application_id), None)
                        st.success(f"Verification updated: {result['decision'] or result['run_status']}.")
                        st.rerun()
            return

        if action.action_type in {
            AssistantActionType.CONFIRM_ESCALATION,
            AssistantActionType.CONFIRM_REVERIFICATION,
            AssistantActionType.CONFIRM_FEEDBACK,
        }:
            col_confirm, col_cancel = st.columns(2)
            if col_cancel.button("Cancel", key=f"assistant_confirm_cancel_{action.action_id}"):
                st.session_state.pop(_action_key(application_id), None)
                st.rerun()
            if col_confirm.button("Confirm action", type="primary", key=f"assistant_confirm_ok_{action.action_id}"):
                try:
                    if action.action_type == AssistantActionType.CONFIRM_ESCALATION:
                        result = service.escalate_to_reviewer(
                            application_id, action.issue_id, confirmed=True, rationale=action.rationale,
                        )
                    elif action.action_type == AssistantActionType.CONFIRM_REVERIFICATION:
                        result = service.request_reverification(
                            application_id, action.issue_id, confirmed=True, rationale=action.rationale,
                        )
                    else:
                        result = service.submit_feedback(
                            application_id, action.issue_id,
                            action.feedback_action or FeedbackAction.REQUEST_HUMAN_REVIEW,
                            action.expected_cycle, confirmed=True, rationale=action.rationale,
                        )
                except (ValueError, PermissionError) as exc:
                    st.error(f"Action could not be completed: {exc}")
                    return
                service.record_message(
                    ChatRole.ASSISTANT,
                    (
                        f"Confirmed action completed. Run status: {result.get('run_status')}, "
                        f"decision: {result.get('decision') or 'N/A'}."
                    ),
                )
                st.session_state.pop(_action_key(application_id), None)
                st.success("Application updated.")
                st.rerun()


def _render_resumption_summary(runtime, run_id: UUID | None) -> None:
    if run_id is None:
        return
    with runtime.pool.connection() as conn:
        report = VendorRepository(conn).get_run_report(run_id)
    if report is None:
        return
    decision_history = report.get("decision_history") or []
    reexecuted = [
        {
            "Cycle": event["sequence_no"] // 100,
            "Stage": event["stage"],
            "Checks re-executed": ", ".join(event["safe_payload"].get("checks", [])) or "None",
        }
        for event in report.get("events", [])
        if event["sequence_no"] >= 100 and event["stage"] in {"verify", "screen"}
    ]
    if decision_history or reexecuted:
        with st.expander("Decision & resumption history", expanded=len(decision_history) > 1):
            if decision_history:
                st.dataframe([{
                    "Cycle": row["feedback_cycle"],
                    "Decision": row["decision"],
                    "Summary": row["summary"],
                    "Recorded at": row["created_at"],
                } for row in decision_history], hide_index=True)
            if reexecuted:
                st.dataframe(reexecuted, hide_index=True)


def render_assistant(runtime, applications: list[dict], *, default_run_id: UUID | None = None) -> None:
    st.header("Onboarding assistant")
    st.caption(
        "Ask about application status, pending issues, document checks, or resolution steps. "
        "Sensitive identifiers and PDFs are submitted only through secure forms below."
    )
    application_id = _select_application(
        applications, default_run_id, st.session_state.get("assistant_application_id"),
    )
    if application_id is None:
        return

    actor = FeedbackActor(
        actor_id="streamlit-vendor",
        role=ResponsibleActor.VENDOR,
        application_id=application_id,
    )
    service = AssistantService(runtime, actor)
    status = service.get_application_status(application_id)
    issues = service.get_pending_issues(application_id)
    docs = service.get_document_status(application_id)
    scenario = get_demo_scenario(status.get("scenario_key")) if status.get("is_demo") else None
    if status.get("current_run_id"):
        st.session_state["latest_run_id"] = UUID(status["current_run_id"])
    _render_status_and_issues(status, issues, docs)
    _render_resumption_summary(runtime, UUID(status["current_run_id"]) if status.get("current_run_id") else None)

    if issues["issues"] and _action_key(application_id) not in st.session_state:
        first_issue = issues["issues"][0]
        issue_id = UUID(first_issue["issue_id"])
        actions = set(first_issue["allowed_actions"])
        q1, q2, q3 = st.columns(3)
        if FeedbackAction.CORRECT_INFORMATION.value in actions and q1.button("Open correction form"):
            field_name = first_issue["affected_field"] or "legal_name"
            proposed = service.propose_field_update(application_id, issue_id, field_name, first_issue["reason"])
            st.session_state[_action_key(application_id)] = proposed["pending_action"]
            st.rerun()
        if FeedbackAction.REPLACE_DOCUMENT.value in actions and q2.button("Upload replacement PDF"):
            slot = issue_document_slot(first_issue) or DocumentType.BANK_PROOF
            proposed = service.request_document(
                application_id, issue_id, slot, first_issue["reason"],
            )
            st.session_state[_action_key(application_id)] = proposed["pending_action"]
            st.rerun()
        if FeedbackAction.REQUEST_HUMAN_REVIEW.value in actions and q3.button("Escalate to reviewer"):
            proposed = service.escalate_to_reviewer(application_id, issue_id, confirmed=False)
            st.session_state[_action_key(application_id)] = proposed["pending_action"]
            st.rerun()

    raw_pending = st.session_state.get(_action_key(application_id))
    if raw_pending:
        _render_pending_action(
            service, application_id, PendingAssistantAction.model_validate(raw_pending), scenario=scenario,
        )

    st.subheader("Conversation")
    for item in service.list_messages():
        with st.chat_message(item["role"]):
            st.markdown(item["redacted_content"])

    prompt = st.chat_input("Ask about status, pending issues, corrections, or reviewer escalation")
    if prompt:
        response = run_assistant_turn(runtime, actor, prompt)
        if response.pending_action is not None:
            st.session_state[_action_key(application_id)] = response.pending_action.model_dump(mode="json")
        st.rerun()
