import streamlit as st
from psycopg import Error
from psycopg_pool import PoolTimeout
from pydantic import ValidationError

from src.database.connection import create_pool
from src.database.repository import VendorRepository
from src.settings import OpenRouterSettings, Settings, load_policy
from src.ui.dashboard import select_run
from src.ui.report import render_inbox, render_report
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
    return pool, graph, provider.configured


def main():
    st.set_page_config(page_title="VendorGuard AI", layout="wide")
    st.title("VendorGuard AI")
    st.caption("Vendor onboarding and internal verification")
    st.sidebar.caption("Checks compare submitted details, documents, and internal records. They do not verify with a bank or government agency.")
    view = st.sidebar.radio("Workspace", ["Submit vendor", "Run dashboard", "Vendor inbox"])
    try:
        pool, graph, provider_configured = backend()
    except (ValidationError, OSError, ValueError):
        st.error("Backend configuration is incomplete. Check DATABASE_URL, APP_HMAC_SECRET, and the policy file.")
        return

    try:
        if view == "Submit vendor":
            result = render_submission(graph, provider_configured)
            if result is not None:
                st.session_state["latest_run_id"] = result.run_id
                if result.run_id is None:
                    st.error("The submission could not be saved. Check the database and try again.")
            run_id = st.session_state.get("latest_run_id")
        else:
            inbox = view == "Vendor inbox"
            with pool.connection() as conn:
                repository = VendorRepository(conn)
                runs = repository.list_recent_runs()
                counts = {} if inbox else repository.run_counts()
            run_id = select_run(runs, counts, inbox=inbox)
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
    except (Error, PoolTimeout):
        st.error("Run data is unavailable. Check the PostgreSQL connection and schema initialization.")


main()
