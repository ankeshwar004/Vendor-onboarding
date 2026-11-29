import streamlit as st


def _label(value):
    return str(value or "").replace("_", " ").capitalize()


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
    st.subheader("Verification report")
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
            st.text(f"• {action}")
    if run["reason_codes"]:
        st.caption("Decision reasons · " + ", ".join(run["reason_codes"]))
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
        if report["events"]:
            st.dataframe([{
                "Stage": _label(event["stage"]), "Event": _label(event["event_type"]),
                "Status": _label(event["status"]), "Recorded at": event["created_at"],
            } for event in report["events"]], hide_index=True)
