from uuid import UUID

import streamlit as st


def select_run(runs, counts, *, inbox=False, summary=None):
    st.header("Vendor inbox" if inbox else "Run dashboard")
    filtered_runs = runs
    if not inbox:
        metrics = summary or {
            "total_applications": sum(counts.values()),
            "approved": counts.get("APPROVED", 0),
            "pending": counts.get("PENDING", 0),
            "rejected": counts.get("REJECTED", 0),
            "failed": counts.get("FAILED", 0),
        }
        stats = st.columns(5)
        for column, (label, count) in zip(stats, (
            ("Total applications", metrics["total_applications"]),
            ("Approved", metrics["approved"]),
            ("Pending review", metrics["pending"]),
            ("Rejected", metrics["rejected"]),
            ("Failed runs", metrics["failed"]),
        ), strict=True):
            column.metric(label, count)

        origin = st.radio(
            "Submission origin", ["All", "Demo scenarios", "Manual submissions"], horizontal=True,
        )
        if origin == "Demo scenarios":
            filtered_runs = [row for row in runs if row.get("is_demo")]
        elif origin == "Manual submissions":
            filtered_runs = [row for row in runs if not row.get("is_demo")]

        st.subheader("Recent runs")
        if filtered_runs:
            st.dataframe([{
                "Run ID": str(row["id"]),
                "Origin": "Demo" if row.get("is_demo") else "Manual",
                "Scenario": row.get("scenario_name") or "Manual submission",
                "Vendor": row.get("legal_name") or "",
                "Started at": row["started_at"],
                "Duration (s)": round(float(row["duration_seconds"]), 2)
                if row.get("duration_seconds") is not None else None,
                "Execution": row["status"],
                "Decision": row["decision"],
                "Cycles": row.get("feedback_cycle", 0),
                "Reasoning": row.get("decision_summary") or "",
            } for row in filtered_runs], hide_index=True)
        else:
            st.info("No runs have been recorded.")
    options = {row["id"]: row for row in filtered_runs}
    selected = st.selectbox(
        "Recent run", options, index=None, placeholder="Choose a run",
        format_func=lambda run_id: (
            f"{'[Demo] ' if options[run_id].get('is_demo') else ''}"
            f"{options[run_id]['decision'] or options[run_id]['status']} · "
            f"{options[run_id].get('scenario_name') or run_id}"
        ),
    )
    lookup = st.text_input("Or look up a run ID")
    if lookup.strip():
        try:
            return UUID(lookup.strip())
        except ValueError:
            st.warning("Enter a valid run ID.")
            return None
    return selected
