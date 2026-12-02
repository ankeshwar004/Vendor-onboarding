import hmac
import os

import streamlit as st
from psycopg import Error
from psycopg_pool import PoolTimeout
from pydantic import ValidationError

from src.database.connection import create_pool
from src.database.repository import VendorRepository
from src.settings import OpenRouterSettings, Settings, load_policy
from src.ui.assistant import render_assistant
from src.ui.dashboard import select_run
from src.ui.demo import render_demo_scenarios
from src.ui.report import render_inbox, render_report
from src.ui.feedback import render_feedback
from src.ui.submit import render_submission
from src.workflow.graph import build_graph


@st.cache_resource
def backend():
    settings = Settings()
    policy, provider = load_policy(), OpenRouterSettings()
    pool = create_pool(settings)
    pool.open()
    try:
        graph = build_graph(pool, settings, policy, provider)
    except Exception:
        pool.close()
        raise
    return pool, graph, provider.configured, policy


def require_access() -> bool:
    """Protect a public deployment when APP_ACCESS_PASSWORD is configured."""
    expected = os.getenv("APP_ACCESS_PASSWORD", "").strip()
    if not expected or st.session_state.get("access_granted") is True:
        return True
    st.subheader("Restricted access")
    supplied = st.text_input("Access password", type="password", key="access_password")
    if st.button("Continue", type="primary"):
        if hmac.compare_digest(supplied, expected):
            st.session_state["access_granted"] = True
            st.rerun()
        else:
            st.error("Access denied.")
    return False


def main():
    st.set_page_config(page_title="VendorGuard AI", layout="wide")
    st.markdown("""
        <style>
        .block-container {max-width: 1180px; padding-top: 2rem; padding-bottom: 3rem;}
        [data-testid="stMetric"] {background: #f0f7f6; border: 1px solid #dce9e7; border-radius: 12px; padding: 14px;}
        [data-testid="stForm"], [data-testid="stVerticalBlockBorderWrapper"] {border-radius: 14px;}
        </style>
    """, unsafe_allow_html=True)
    st.title("VendorGuard AI")
    st.caption("PROCUREMENT OPERATIONS  /  VENDOR ONBOARDING")
    st.caption("Explainable vendor onboarding and internal verification")
    if not require_access():
        return
    st.sidebar.title("Operations workspace")
    st.sidebar.caption("Checks compare submitted details, documents, and internal records. They do not verify with a bank or government agency.")
    view = st.sidebar.radio(
        "Workspace",
        ["Demo scenarios", "Submit vendor", "Run dashboard", "Vendor inbox", "Vendor assistant"],
        key="workspace_view",
    )
    try:
        pool, graph, provider_configured, policy = backend()
    except (ValidationError, OSError, ValueError, Error, PoolTimeout):
        st.error("Backend configuration is incomplete. Check DATABASE_URL, APP_HMAC_SECRET, and the policy file.")
        return

    try:
        if view == "Submit vendor":
            result = render_submission(graph, provider_configured, policy)
            if result is not None:
                st.session_state["latest_run_id"] = result.run_id
                if result.run_id is None:
                    st.error("The submission could not be saved. Check the database and try again.")
            run_id = st.session_state.get("latest_run_id")
        elif view == "Demo scenarios":
            render_demo_scenarios(graph, provider_configured, policy)
            return
        elif view == "Vendor assistant":
            with pool.connection() as conn:
                applications = VendorRepository(conn).list_recent_applications()
            render_assistant(graph, applications, default_run_id=st.session_state.get("latest_run_id"))
            return
        else:
            inbox = view == "Vendor inbox"
            with pool.connection() as conn:
                repository = VendorRepository(conn)
                runs = repository.list_recent_runs()
                counts = {} if inbox else repository.run_counts()
                summary = None if inbox else repository.dashboard_summary()
            run_id = select_run(runs, counts, inbox=inbox, summary=summary)
        if run_id is None:
            return
        with pool.connection() as conn:
            report = VendorRepository(conn).get_run_report(run_id)
        if report is None:
            st.info("No run was found for that ID.")
        elif view == "Vendor inbox":
            render_inbox(report)
        else:
            render_report(report)
            render_feedback(graph, report)
    except (Error, PoolTimeout):
        st.error("Run data is unavailable. Check the PostgreSQL connection and schema initialization.")


main()
