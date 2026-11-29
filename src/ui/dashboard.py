from uuid import UUID

import streamlit as st


def select_run(runs, counts, *, inbox=False):
    st.header("Vendor inbox" if inbox else "Run dashboard")
    if not inbox:
        stats = st.columns(4)
        for column, (label, count) in zip(stats, (
            ("Total runs", sum(counts.values())), ("Approved", counts.get("APPROVED", 0)),
            ("Pending review", counts.get("PENDING", 0)), ("Rejected", counts.get("REJECTED", 0)),
        ), strict=True):
            column.metric(label, count)
        st.subheader("Recent runs")
        if runs:
            st.dataframe([{
                "Run ID": str(row["id"]), "Started at": row["started_at"],
                "Execution": row["status"], "Decision": row["decision"],
            } for row in runs], hide_index=True)
        else:
            st.info("No runs have been recorded.")
    options = {row["id"]: row for row in runs}
    selected = st.selectbox(
        "Recent run", options, index=None, placeholder="Choose a run",
        format_func=lambda run_id: f"{options[run_id]['decision'] or options[run_id]['status']} · {run_id}",
    )
    lookup = st.text_input("Or look up a run ID")
    if lookup.strip():
        try:
            return UUID(lookup.strip())
        except ValueError:
            st.warning("Enter a valid run ID.")
            return None
    return selected
