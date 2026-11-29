import streamlit as st

from src.models.schemas import DocumentType
from src.ui.submit import SUBMISSION_WIDGET_KEYS

_DOCUMENT_LABELS = {
    DocumentType.GST_CERTIFICATE.value: "GST registration certificate",
    DocumentType.PAN_DOCUMENT.value: "PAN document",
    DocumentType.BANK_PROOF.value: "Bank account ownership proof",
}


def _label(value):
    return str(value or "").replace("_", " ").capitalize()


def _reset_submission() -> None:
    for key in ("latest_run_id", *SUBMISSION_WIDGET_KEYS, *(item.value for item in DocumentType)):
        st.session_state.pop(key, None)
    st.session_state["workspace_view"] = "Submit vendor"


def render_inbox(report):
    st.subheader("Vendor inbox")
    notifications = report["notifications"]
    if not notifications:
        st.info("No notification has been recorded for this run.")
    for notification in notifications:
        with st.container(border=True):
            st.text(notification["subject"])
            st.caption(f"{_label(notification['channel'])} · {_label(notification['status'])}")
            if notification["delivered_at"]:
                st.caption(notification["delivered_at"].isoformat(timespec="seconds"))
            st.text(notification["body"])


def render_report(report):
    run = report["run"]
    heading, reset = st.columns([5, 1])
    heading.subheader("Verification report")
    reset.button(
        "Start new", type="secondary", use_container_width=True,
        on_click=_reset_submission,
    )
    st.caption(f"Run {run['id']} · Policy {run['policy_version']}")
    decision = run["decision"]
    if run["status"] == "FAILED":
        st.error(f"Workflow interrupted · {run['error_code'] or 'Unknown error'}")
    elif decision:
        show = {"APPROVED": st.success, "PENDING": st.warning, "REJECTED": st.error}.get(decision, st.info)
        show(f"{_label(decision)} · {run['decision_summary']}")
    else:
        st.info(f"Run status · {_label(run['status'])}")
    if run["corrective_actions"]:
        st.markdown("**Corrective actions**")
        for action in run["corrective_actions"]:
            st.markdown(f"- {action}")

    st.markdown("**Document status**")
    uploaded = {document["expected_type"]: document for document in report["documents"]}
    for column, (document_type, label) in zip(st.columns(3), _DOCUMENT_LABELS.items(), strict=True):
        document = uploaded.get(document_type)
        if document is None:
            status = "Missing"
        elif document["classified_type"] and document["classified_type"] != document_type:
            status = "Wrong document type"
        elif document["classified_type"] == document_type:
            status = "Received"
        else:
            status = "Needs review"
        column.metric(label, status)

    render_inbox(report)
    checks_tab, evidence_tab, events_tab = st.tabs(["Checks", "Document evidence", "Audit trail"])
    with checks_tab:
        if report["checks"]:
            st.dataframe([{
                "Check": _label(row["check_code"]), "Result": row["status"],
                "Submitted": row["submitted_value_masked"], "Document": row["extracted_value_masked"],
                "Similarity (%)": row["similarity_score"], "Page": row["page_number"], "Detail": row["message"],
            } for row in report["checks"]], hide_index=True)
        else:
            st.info("No verification checks have been recorded.")
    with evidence_tab:
        st.caption("Evidence is shown by document and page. Sensitive values and excerpts stay masked.")
        extraction_notes = {
            item["id"]: item["warnings"]
            for event in report["events"] if event["stage"] == "extract"
            for item in event["safe_payload"].get("documents", [])
        }
        for document in report["documents"]:
            st.markdown(f"**{_label(document['expected_type'])}**")
            st.caption(f"Detected type · {_label(document['classified_type']) or 'Unavailable'}")
            notes = extraction_notes.get(str(document["id"]), [])
            if notes:
                st.caption("Extraction notes · " + ", ".join(notes))
            fields = [{
                "Field": _label(row["field_name"]), "Value": row["value_masked"], "Page": row["page_number"],
                "Confidence": row["confidence"], "Excerpt": row["evidence_excerpt"],
            } for row in report["extractions"] if row["document_id"] == document["id"]]
            if fields:
                st.dataframe(fields, hide_index=True)
            else:
                st.caption("No verified fields were recorded for this upload.")
        if not report["documents"]:
            st.info("No documents were recorded for this run.")
    with events_tab:
        with st.expander("Audit details", expanded=False):
            st.caption("Technical reason codes")
            st.code("\n".join(run["reason_codes"]) if run["reason_codes"] else "None", language=None)
            if run["error_code"]:
                st.caption(f"Error code · {run['error_code']}")
        if report["events"]:
            st.dataframe([{
                "Stage": _label(event["stage"]), "Event": _label(event["event_type"]),
                "Status": _label(event["status"]), "Recorded at": event["created_at"],
            } for event in report["events"]], hide_index=True)
