from uuid import UUID, uuid4

import streamlit as st

from src.database.repository import VendorRepository
from src.services.demo import (
    DemoScenario, inspect_scenario_documents, list_demo_scenarios,
    load_scenario_submission, prepare_demo_environment,
)
from src.settings import Policy
from src.ui.report import render_inbox
from src.ui.feedback import render_feedback
from src.utils.logger import mask_last_four
from src.workflow.graph import run_submission


def build_live_stage_rows(
    seen: dict[str, dict], *, failed_stage: str | None = None, running_stage: str | None = None,
) -> list[dict[str, str]]:
    """Derive applicable workflow stage statuses strictly from observed runtime events."""
    extract_payload = seen.get("extract")
    docs = extract_payload.get("documents", []) if isinstance(extract_payload, dict) else []
    methods = {
        method
        for doc in docs
        for method in (doc.get("methods") or [])
    }
    warnings = {
        warning
        for doc in docs
        for warning in (doc.get("warnings") or [])
    }
    has_extract = "extract" in seen
    ocr_applicable = "ocr" in methods or any("OCR" in code for code in warnings)
    vision_applicable = "vision" in methods or any("VISION" in code for code in warnings)

    def _status(node: str, *, applicable: bool = True, warn_fail: bool = False) -> str:
        if failed_stage == node:
            return "Failed"
        if running_stage == node:
            return "Running"
        if not applicable:
            return "Skipped"
        if node in seen:
            return "Failed" if warn_fail else "Completed"
        return "Pending"

    rows = [
        {"Stage": "Input validation", "Status": _status("validate")},
        {"Stage": "Document classification", "Status": _status("extract", applicable=has_extract or running_stage == "extract")},
        {
            "Stage": "Native text extraction",
            "Status": _status("extract", applicable=has_extract and "native_text" in methods),
        },
    ]
    if ocr_applicable:
        ocr_failed = "OCR_UNAVAILABLE" in warnings or "PDF_OCR_LOW_CONFIDENCE" in warnings
        rows.append({"Stage": "OCR", "Status": _status("extract", warn_fail=ocr_failed)})
    if vision_applicable:
        vision_failed = any(
            code.startswith("VISION_") or code.startswith("OPENROUTER_") for code in warnings
        ) and "vision" not in methods
        rows.append({"Stage": "Vision LLM", "Status": _status("extract", warn_fail=vision_failed)})
    if has_extract:
        rows.append({"Stage": "Evidence fusion", "Status": _status("extract")})

    rows.extend([
        {"Stage": "Cross-document verification", "Status": _status("verify")},
        {"Stage": "Vendor screening", "Status": _status("screen")},
        {"Stage": "Policy decision", "Status": _status("decide")},
    ])

    notify_node = next((name for name in ("approved", "rejected", "persist_pending") if name in seen), None)
    if notify_node:
        rows.append({"Stage": "Vendor notification", "Status": _status(notify_node)})
    elif failed_stage in {"approved", "rejected", "persist_pending"}:
        rows.append({"Stage": "Vendor notification", "Status": "Failed"})

    if "persist_pending" in seen or "wait_feedback" in seen:
        rows.append({"Stage": "Feedback waiting state", "Status": "Waiting for feedback"})
    return rows


def _render_stage_table(placeholder, rows: list[dict[str, str]]) -> None:
    icons = {
        "Completed": "Completed",
        "Running": "Running",
        "Skipped": "Skipped",
        "Failed": "Failed",
        "Waiting for feedback": "Waiting for feedback",
        "Pending": "Pending",
    }
    placeholder.dataframe(
        [{"Stage": item["Stage"], "Status": icons.get(item["Status"], item["Status"])} for item in rows],
        hide_index=True,
    )


def _open_assistant(application_id: UUID) -> None:
    st.session_state["assistant_application_id"] = application_id
    st.session_state["workspace_view"] = "Vendor assistant"
    st.rerun()


def _render_scenario_input(scenario: DemoScenario) -> None:
    data = scenario.input_data
    masked_form = {
        "legal_name": data["legal_name"],
        "contact_name": data["contact_name"],
        "contact_email": data["contact_email"],
        "contact_phone": data["contact_phone"],
        "gstin": mask_last_four(data["gstin"]),
        "pan": mask_last_four(data["pan"]),
        "bank_account_holder_name": data["bank_account_holder_name"],
        "bank_account_number": mask_last_four(data["bank_account_number"]),
        "ifsc": data["ifsc"],
    }
    st.markdown("**Pre-filled form (masked synthetic values)**")
    st.json(masked_form)
    st.markdown("**Synthetic PDF documents**")
    for doc in inspect_scenario_documents(scenario):
        with st.container(border=True):
            st.caption(f"{doc['slot']} · {doc['filename']} · {doc['page_count']} page(s) · {doc['byte_size']} bytes")
            st.code(doc["text_preview"], language=None)


def _render_demo_report(report: dict) -> None:
    run = report["run"]
    st.divider()
    st.subheader(f"Execution result · {run.get('scenario_name') or 'Demo run'}")
    duration = run.get("duration_seconds")
    cols = st.columns(4)
    cols[0].metric("Actual decision", run["decision"] or run["status"])
    cols[1].metric("Execution status", run["status"])
    cols[2].metric(
        "Processing time",
        f"{float(duration):.2f} s" if duration is not None else "N/A",
    )
    cols[3].metric("Feedback cycle", str(run.get("feedback_cycle", 0)))

    st.markdown(f"**Decision reasoning:** {run.get('decision_summary') or 'No summary recorded.'}")
    if run.get("reason_codes"):
        st.caption("Reason codes · " + ", ".join(run["reason_codes"]))
    if run.get("corrective_actions"):
        st.markdown("**Corrective actions**")
        for action in run["corrective_actions"]:
            st.markdown(f"- {action}")

    if run["status"] == "WAITING_FEEDBACK":
        if st.button("Open Assistant", type="primary", key=f"open_assistant_demo_{run['id']}"):
            _open_assistant(run["application_id"])

    methods = sorted({item["source"] for item in report.get("extraction_candidates", [])})
    if not methods:
        methods = sorted({
            method
            for event in report.get("events", []) if event["stage"] == "extract"
            for doc in event.get("safe_payload", {}).get("documents", [])
            for method in (doc.get("methods") or [])
        })
    st.caption(
        "Extraction methods used · " + (", ".join(methods) if methods else "None (extraction skipped or failed)")
    )

    tabs = st.tabs(["Verification findings", "Extracted info & evidence", "Pending issues", "Vendor notification"])
    with tabs[0]:
        if report["checks"]:
            st.dataframe([{
                "Check": row["check_code"],
                "Status": row["status"],
                "Severity": row["severity"],
                "Submitted": row["submitted_value_masked"],
                "Document": row["extracted_value_masked"],
                "Similarity (%)": row["similarity_score"],
                "Page": row["page_number"],
                "Detail": row["message"],
            } for row in report["checks"]], hide_index=True)
        else:
            st.info("No verification checks recorded.")
    with tabs[1]:
        if report["extractions"]:
            st.dataframe([{
                "Document ID": str(row["document_id"]),
                "Field": row["field_name"],
                "Masked value": row["value_masked"],
                "Confidence": row["confidence"],
                "Page": row["page_number"],
                "Excerpt": row["evidence_excerpt"],
            } for row in report["extractions"]], hide_index=True)
        if report.get("extraction_candidates"):
            st.caption("Candidate provenance")
            st.dataframe([{
                "Field": row["field_name"],
                "Source": row["source"],
                "Status": row["evidence_status"],
                "Confidence": row["confidence"],
                "OCR conf.": row["ocr_confidence"],
                "Page": row["page_number"],
                "Model": row["model_id"],
            } for row in report["extraction_candidates"]], hide_index=True)
        if not report["extractions"] and not report.get("extraction_candidates"):
            st.info("No extracted fields recorded for this run.")
    with tabs[2]:
        if report.get("pending_issues"):
            st.dataframe([{
                "Cycle": row["feedback_cycle"],
                "Code": row["issue_code"],
                "Type": row["issue_type"],
                "Field": row["affected_field"],
                "Actor": row["responsible_actor"],
                "Status": row["resolution_status"],
                "Required action": row["required_action"],
            } for row in report["pending_issues"]], hide_index=True)
        else:
            st.info("No pending issues recorded.")
    with tabs[3]:
        render_inbox(report)


def render_demo_scenarios(runtime, provider_configured: bool, policy: Policy) -> None:
    st.header("Live demo · Scenario library")
    st.write("Choose a prepared case, inspect its inputs, and execute the actual verification pipeline.")
    overview = st.columns(3)
    overview[0].metric("Happy path", 1)
    overview[1].metric("Edge cases", 4)
    overview[2].metric("Decision types", 3)
    st.caption(
        "Run five isolated, repeatable synthetic onboarding scenarios through the real LangGraph workflow. "
        "Demo records and blocklist seeds are isolated from manual submissions and prior demo runs."
    )
    if not provider_configured:
        st.warning(
            "OpenRouter is not configured. Document extraction steps will record OPENROUTER_NOT_CONFIGURED "
            "and safely route to PENDING without inventing values."
        )

    scenarios = list_demo_scenarios()
    scenario_by_key = {item.key: item for item in scenarios}
    selected_key = st.radio("Select a test case", list(scenario_by_key),
                            format_func=lambda key: scenario_by_key[key].name, key="demo_case")
    selected = scenario_by_key[selected_key]
    for scenario in [selected]:
        with st.container(border=True):
            top_left, top_right = st.columns([4, 2])
            top_left.subheader(scenario.name)
            top_right.markdown(
                f"**Expected outcome:** `{scenario.expected_initial_outcome}`"
                + (
                    f" → `{scenario.expected_resolved_outcome}`"
                    if scenario.expected_resolved_outcome != scenario.expected_initial_outcome
                    else ""
                )
            )
            st.write(scenario.business_problem)
            st.caption(
                f"Vendor: {scenario.input_data['legal_name']} · "
                f"PAN {mask_last_four(scenario.input_data['pan'])} · "
                f"GSTIN {mask_last_four(scenario.input_data['gstin'])} · "
                f"Account {mask_last_four(scenario.input_data['bank_account_number'])} · "
                f"Files: {', '.join(scenario.document_files.values())}"
            )
            st.markdown("**Demonstrates:** " + " · ".join(scenario.features))

            b1, b2 = st.columns(2)
            view_key = f"demo_view_input_{scenario.key}"
            if b1.button("View input", key=f"btn_view_{scenario.key}"):
                st.session_state[view_key] = not st.session_state.get(view_key, False)
            if st.session_state.get(view_key, False):
                _render_scenario_input(scenario)

            if b2.button("Run scenario", type="primary", key=f"btn_run_{scenario.key}"):
                demo_session_id = uuid4()
                st.session_state.pop("demo_latest_run_id", None)
                try:
                    submission, uploads = load_scenario_submission(scenario, demo_session_id=demo_session_id)
                    prepare_demo_environment(runtime.pool, scenario, demo_session_id)
                except (OSError, ValueError):
                    st.error("Could not load the synthetic demo input. Check the fixture files.")
                    return

                status_box = st.status(f"Executing {scenario.name}", expanded=True)
                stage_placeholder = status_box.empty()
                seen_stages: dict[str, dict] = {}
                failed_stage: str | None = None
                _render_stage_table(stage_placeholder, build_live_stage_rows(seen_stages, running_stage="validate"))

                def on_event(stage: str, payload: dict) -> None:
                    nonlocal failed_stage
                    if payload.get("status") == "FAILED":
                        failed_stage = stage
                    if stage == "extract":
                        seen_stages[stage] = {
                            "documents": [
                                {
                                    "id": str(item.document_id),
                                    "type": item.classified_type.value,
                                    "warnings": item.warnings,
                                    "methods": item.extraction_methods,
                                }
                                for item in payload.get("extractions", [])
                            ]
                        }
                    else:
                        seen_stages[stage] = payload
                    _render_stage_table(
                        stage_placeholder,
                        build_live_stage_rows(seen_stages, failed_stage=failed_stage),
                    )

                try:
                    result = run_submission(runtime, submission, uploads, on_event=on_event)
                except Exception:
                    status_box.update(label="Execution interrupted", state="error", expanded=True)
                    st.error("Verification could not finish. Check backend configuration and server logs.")
                    return
                if result.status == "FAILED":
                    status_box.update(label=f"{scenario.name} failed", state="error", expanded=True)
                elif result.status == "WAITING_FEEDBACK":
                    status_box.update(label=f"{scenario.name} waiting for feedback", state="complete", expanded=True)
                else:
                    status_box.update(label=f"{scenario.name} complete", state="complete", expanded=False)
                st.session_state["demo_latest_run_id"] = result.run_id
                st.session_state["demo_latest_scenario_key"] = scenario.key
                st.session_state["latest_run_id"] = result.run_id

    run_id = st.session_state.get("demo_latest_run_id")
    if run_id and st.session_state.get("demo_latest_scenario_key") == selected.key:
        with runtime.pool.connection() as conn:
            report = VendorRepository(conn).get_run_report(run_id)
        if report is not None:
            actual = report["run"].get("decision")
            expected = (selected.expected_resolved_outcome if report["run"].get("feedback_cycle", 0)
                        else selected.expected_initial_outcome)
            if actual == expected:
                st.success(f"Expected decision matched: {actual}")
            elif selected.key == "low_quality_scan" and actual == "APPROVED":
                st.info("Scan approved: extracted evidence met the configured policy. Review the evidence below.")
            elif actual:
                st.warning(f"Expected {expected}; actual {actual}. Review the findings below.")
            _render_demo_report(report)
            render_feedback(runtime, report)
