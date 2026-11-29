import logging
from collections.abc import Callable

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context
from psycopg_pool import ConnectionPool

from src.database.repository import VendorRepository
from src.models.schemas import RunStatus
from src.models.state import VendorOnboardingState, WorkflowSubmission
from src.services.extraction import DocumentExtractor
from src.settings import OpenRouterSettings, Policy, Settings
from src.workflow.nodes import UploadContext, WorkflowNodes

_LOGGER = logging.getLogger(__name__)


def _audit_payload(stage: str, update: dict) -> dict:
    if stage == "validate":
        return {"issues": [issue.code for issue in update["validation_issues"]]}
    if stage == "extract":
        return {"documents": [
            {"id": str(result.document_id), "type": result.classified_type.value, "warnings": result.warnings}
            for result in update["extractions"]
        ]}
    return {}


def _audited(pool: ConnectionPool, stage: str, sequence: int, action: Callable) -> Callable:
    def execute(state: VendorOnboardingState, runtime: Runtime[UploadContext]) -> dict:
        try:
            with pool.connection() as conn:
                repo = VendorRepository(conn)
                update = action(state, conn, runtime.context or UploadContext())
                run_id = update.get("run_id", state.run_id)
                status = update.get("status", RunStatus.RUNNING)
                repo.add_event(run_id, sequence, stage.upper(), stage, status.value,
                               safe_payload=_audit_payload(stage, update))
            return {**update, "current_stage": stage}
        except Exception as exc:
            _LOGGER.error("event=WORKFLOW_FAILED run_id=%s stage=%s error_type=%s",
                          state.run_id, stage, type(exc).__name__)
            if state.run_id is not None:
                try:
                    with pool.connection() as conn:
                        repo = VendorRepository(conn)
                        repo.add_event(state.run_id, sequence, "STAGE_FAILED", stage, "FAILED")
                        repo.finish_run(state.run_id, RunStatus.FAILED, "WORKFLOW_STAGE_FAILED")
                except Exception:
                    _LOGGER.error("event=WORKFLOW_AUDIT_FAILED run_id=%s", state.run_id)
            return {"status": RunStatus.FAILED, "error_code": "WORKFLOW_STAGE_FAILED",
                    "current_stage": stage, "decision": None, "extractions": []}
    return execute


def _next(stage: str) -> Callable:
    def route(state: VendorOnboardingState) -> str:
        return END if state.status == RunStatus.FAILED else stage
    return route


def _after_validation(state: VendorOnboardingState) -> str:
    if state.status == RunStatus.FAILED:
        return END
    return "extract" if state.usable_document_ids else "verify"


def _after_decision(state: VendorOnboardingState) -> str:
    if state.status == RunStatus.FAILED or state.decision is None:
        return END
    return state.decision.decision.value.lower()


def build_graph(
    pool: ConnectionPool, settings: Settings, policy: Policy, provider: OpenRouterSettings,
    *, extractor: DocumentExtractor | None = None,
):
    nodes = WorkflowNodes(settings, policy, provider, extractor or DocumentExtractor(provider, policy))
    graph = StateGraph(VendorOnboardingState, input_schema=WorkflowSubmission, context_schema=UploadContext)
    
    
    for sequence, (stage, action) in enumerate((
        ("initialize", nodes.initialize), ("validate", nodes.validate), ("extract", nodes.extract),
        ("verify", nodes.verify), ("screen", nodes.screen), ("decide", nodes.decide),
        ("approved", nodes.finalize), ("pending", nodes.finalize), ("rejected", nodes.finalize),
    ), start=1):
        graph.add_node(stage, _audited(pool, stage, sequence, action))
    graph.add_edge(START, "initialize")
    for source, target in (("initialize", "validate"), ("extract", "verify"),
                           ("verify", "screen"), ("screen", "decide")):
        graph.add_conditional_edges(source, _next(target), [target, END])
    graph.add_conditional_edges("validate", _after_validation, ["extract", "verify", END])
    graph.add_conditional_edges("decide", _after_decision, ["approved", "pending", "rejected", END])
    for stage in ("approved", "pending", "rejected"):
        graph.add_edge(stage, END)
    return graph.compile()


def run_submission(
    graph, submission: WorkflowSubmission, uploads: UploadContext,
    *, on_stage: Callable[[str, bool], None] | None = None,
) -> VendorOnboardingState:
    """Invoke the compiled graph without tracing sensitive form or document contents."""
    with tracing_context(enabled=False):
        inputs = {"input": submission.input, "documents": submission.documents}
        if on_stage is None:
            output = graph.invoke(inputs, context=uploads)
        else:
            for mode, data in graph.stream(inputs, context=uploads, stream_mode=["updates", "values"]):
                if mode == "values":
                    output = data
                else:
                    for stage, update in data.items():
                        on_stage(stage, update.get("status") == RunStatus.FAILED)
    return VendorOnboardingState.model_validate(output)


if __name__ == "__main__":

    from IPython.display import Image, display
    from pathlib import Path
    import os
    
    img = Image(build_graph().get_graph().draw_mermaid_png())
    
    PNG_PATH = Path.join(Path(__file__).resolve().parents[1], "docs", "images")
    
    os.makedirs(PNG_PATH, exist_ok=True)
    
    path = os.path.join(PNG_PATH, "data_agent_graph.png")
    with open(path, "wb") as f:
        f.write(img.data)