import logging
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from psycopg_pool import ConnectionPool

from src.database.repository import VendorRepository
from src.models.schemas import (
    FeedbackAction, FeedbackActor, FeedbackCommand, RunStatus, UploadedDocument,
    VendorSubmissionInput,
)
from src.models.state import VendorOnboardingState, WorkflowSubmission
from src.services.extraction import DocumentExtractor
from src.services.storage import DocumentStorage, create_document_storage, document_object_key
from src.services.resolution import validate_feedback
from src.services.validation import normalize_name, normalize_submission, valid_account
from src.settings import OpenRouterSettings, Policy, Settings
from src.utils.logger import account_fingerprint
from src.workflow.checkpoint import create_postgres_checkpointer
from src.workflow.nodes import UploadContext, WorkflowContext, WorkflowNodes

_LOGGER = logging.getLogger(__name__)


@dataclass
class DurableWorkflow:
    graph: object
    pool: ConnectionPool
    storage: DocumentStorage
    settings: Settings
    policy: Policy
    provider: OpenRouterSettings
    checkpoint_pool: ConnectionPool | None = None


def _audit_payload(stage: str, update: dict) -> dict:
    if stage == "validate":
        return {"issues": [issue.code for issue in update["validation_issues"]]}
    if stage == "extract":
        return {"documents": [
            {
                "id": str(item.document_id),
                "type": item.classified_type.value,
                "warnings": item.warnings,
                "methods": item.extraction_methods,
            }
            for item in update.get("extractions", [])
        ]}
    if stage in {"verify", "screen"}:
        return {"checks": update.get("last_executed_checks", [])}
    return {}


def _audited(pool: ConnectionPool, stage: str, sequence: int, action: Callable) -> Callable:
    def execute(state: VendorOnboardingState, runtime: Runtime[WorkflowContext]) -> dict:
        try:
            with pool.connection() as conn:
                repo = VendorRepository(conn)
                update = action(state, conn, runtime.context)
                status = update.get("status", RunStatus.RUNNING)
                event_sequence = state.feedback_cycle * 100 + sequence
                repo.add_event(
                    state.run_id, event_sequence, stage.upper(), stage, status.value,
                    safe_payload=_audit_payload(stage, update),
                )
            return {**update, "current_stage": stage}
        except Exception as exc:
            _LOGGER.error(
                "event=WORKFLOW_FAILED run_id=%s stage=%s error_type=%s",
                state.run_id, stage, type(exc).__name__,
            )
            try:
                with pool.connection() as conn:
                    repo = VendorRepository(conn)
                    repo.add_event(
                        state.run_id, state.feedback_cycle * 100 + sequence,
                        "STAGE_FAILED", stage, "FAILED",
                    )
                    repo.finish_run(state.run_id, RunStatus.FAILED, "WORKFLOW_STAGE_FAILED")
            except Exception:
                _LOGGER.error("event=WORKFLOW_AUDIT_FAILED run_id=%s", state.run_id)
            return {
                "status": RunStatus.FAILED, "error_code": "WORKFLOW_STAGE_FAILED",
                "current_stage": stage, "decision": None, "extractions": [],
            }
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
    return "plan_issues" if state.decision.decision.value == "PENDING" else state.decision.decision.value.lower()


def _wait_feedback(state: VendorOnboardingState) -> dict:
    payload = interrupt({
        "application_id": str(state.application_id),
        "feedback_cycle": state.feedback_cycle,
        "issue_ids": [str(item.issue_id) for item in state.pending_issues],
    })
    return {"feedback": FeedbackCommand.model_validate(payload)}


def build_graph(
    pool: ConnectionPool, settings: Settings, policy: Policy, provider: OpenRouterSettings,
    *, extractor: DocumentExtractor | None = None, storage: DocumentStorage | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> DurableWorkflow:
    storage = storage or create_document_storage(settings)
    checkpoint_pool = None
    if checkpointer is None:
        checkpointer, checkpoint_pool = create_postgres_checkpointer(settings)
    nodes = WorkflowNodes(settings, policy, provider, extractor or DocumentExtractor(provider, policy))
    builder = StateGraph(
        VendorOnboardingState, input_schema=WorkflowSubmission, context_schema=WorkflowContext,
    )
    for sequence, (stage, action) in enumerate((
        ("initialize", nodes.initialize), ("validate", nodes.validate), ("extract", nodes.extract),
        ("verify", nodes.verify), ("screen", nodes.screen), ("decide", nodes.decide),
        ("approved", nodes.finalize), ("rejected", nodes.finalize),
        ("plan_issues", nodes.plan_issues), ("persist_pending", nodes.persist_pending),
        ("apply_feedback", nodes.apply_feedback),
    ), start=1):
        builder.add_node(stage, _audited(pool, stage, sequence, action))
    builder.add_edge(START, "initialize")
    for source, target in (("initialize", "validate"), ("extract", "verify"),
                           ("verify", "screen"), ("screen", "decide")):
        builder.add_conditional_edges(source, _next(target), [target, END])
    builder.add_conditional_edges("validate", _after_validation, ["extract", "verify", END])
    builder.add_conditional_edges("decide", _after_decision, ["approved", "plan_issues", "rejected", END])
    builder.add_node("wait_feedback", _wait_feedback)
    builder.add_conditional_edges("plan_issues", _next("persist_pending"), ["persist_pending", END])
    builder.add_conditional_edges("persist_pending", _next("wait_feedback"), ["wait_feedback", END])
    builder.add_edge("wait_feedback", "apply_feedback")
    builder.add_conditional_edges("apply_feedback", _next("validate"), ["validate", END])
    for stage in ("approved", "rejected"):
        builder.add_edge(stage, END)
    return DurableWorkflow(
        builder.compile(checkpointer=checkpointer), pool, storage,
        settings, policy, provider, checkpoint_pool,
    )


def _prepare_submission(
    runtime: DurableWorkflow, submission: WorkflowSubmission, uploads: UploadContext,
    settings: Settings, policy: Policy, provider: OpenRouterSettings,
) -> tuple[WorkflowSubmission, bool]:
    form = normalize_submission(submission.input or VendorSubmissionInput())
    documents: list[UploadedDocument] = []
    next_versions: dict[str, int] = {}
    for original in submission.documents:
        slot = original.expected_type.value
        version = max(original.version, next_versions.get(slot, 1))
        next_versions[slot] = version + 1
        document = original.model_copy(update={"version": version})
        data = uploads.pdfs.get(document.document_id)
        if data is None or len(data) != document.byte_size or sha256(data).hexdigest() != document.sha256:
            documents.append(document)
            continue
        key = document_object_key(
            str(submission.application_id), str(document.document_id), document.version, document.sha256,
        )
        runtime.storage.put(key, data, document.sha256)
        documents.append(document.model_copy(update={"storage_path": key}))

    account = form.bank_account_number.get_secret_value()
    fingerprint = account_fingerprint(account, settings.app_hmac_secret) if valid_account(account, policy) else None
    with runtime.pool.connection() as conn:
        repo = VendorRepository(conn)
        existed = repo.get_run(submission.run_id) is not None
        repo.create_application(
            submission.application_id, submission.thread_id,
            is_demo=submission.is_demo, scenario_key=submission.scenario_key,
            scenario_name=submission.scenario_name, demo_session_id=submission.demo_session_id,
        )
        application = repo.get_application(submission.application_id)
        if application["thread_id"] != submission.thread_id:
            raise ValueError("APPLICATION_THREAD_MISMATCH")
        repo.create_submission(
            submission.submission_id, application_id=submission.application_id,
            legal_name=form.legal_name, normalized_legal_name=normalize_name(form.legal_name),
            contact_name=form.contact_name, contact_email=form.contact_email,
            contact_phone=form.contact_phone, gstin=form.gstin, pan=form.pan,
            bank_holder_name=form.bank_account_holder_name,
            normalized_bank_holder_name=normalize_name(form.bank_account_holder_name),
            account_fingerprint=fingerprint, account_last4=account[-4:] if fingerprint else None,
            ifsc=form.ifsc, is_demo=submission.is_demo,
            scenario_name=submission.scenario_name, demo_session_id=submission.demo_session_id,
        )
        for document in documents:
            repo.add_document(
                submission.submission_id, document, application_id=submission.application_id,
                storage_backend=runtime.storage.backend_name,
            )
        repo.create_run(
            submission.run_id, submission.submission_id, application_id=submission.application_id,
            thread_id=submission.thread_id, graph_version="2", policy_version=policy.version,
            llm_model=provider.model.strip() or None, is_demo=submission.is_demo,
            scenario_name=submission.scenario_name, demo_session_id=submission.demo_session_id,
        )
    return submission.model_copy(update={"input": form, "documents": documents}), existed


def _config(thread_id: UUID) -> dict:
    return {"configurable": {"thread_id": str(thread_id)}}


def _input(submission: WorkflowSubmission) -> dict:
    return {
        "application_id": submission.application_id, "thread_id": submission.thread_id,
        "run_id": submission.run_id, "submission_id": submission.submission_id,
        "input": submission.input, "documents": submission.documents,
        "is_demo": submission.is_demo, "scenario_key": submission.scenario_key,
        "scenario_name": submission.scenario_name, "demo_session_id": submission.demo_session_id,
    }


def run_submission(
    runtime: DurableWorkflow, submission: WorkflowSubmission, uploads: UploadContext,
    *, on_stage: Callable[[str, bool], None] | None = None,
    on_event: Callable[[str, dict], None] | None = None,
    settings: Settings | None = None, policy: Policy | None = None,
    provider: OpenRouterSettings | None = None,
) -> VendorOnboardingState:
    """Persist uploads, then run or recover an application using its durable thread."""
    settings = settings or runtime.settings
    policy = policy or runtime.policy
    provider = provider or runtime.provider
    prepared, existed = _prepare_submission(runtime, submission, uploads, settings, policy, provider)
    config, context = _config(prepared.thread_id), WorkflowContext(runtime.storage)
    snapshot = runtime.graph.get_state(config)
    graph_input = None if existed and snapshot.values else _input(prepared)
    with tracing_context(enabled=False):
        if (on_stage is None and on_event is None) or graph_input is None:
            output = runtime.graph.invoke(graph_input, config=config, context=context)
        else:
            output = None
            for mode, data in runtime.graph.stream(
                graph_input, config=config, context=context, stream_mode=["updates", "values"],
            ):
                if mode == "values":
                    output = data
                else:
                    for stage, update in data.items():
                        if stage == "__interrupt__":
                            if on_event is not None:
                                on_event("wait_feedback", {"status": RunStatus.WAITING_FEEDBACK})
                            continue
                        payload = update if isinstance(update, dict) else {}
                        if on_stage is not None:
                            on_stage(stage, payload.get("status") == RunStatus.FAILED)
                        if on_event is not None:
                            on_event(stage, payload)
    return VendorOnboardingState.model_validate(output or runtime.graph.get_state(config).values)


def get_workflow_state(runtime: DurableWorkflow, application_id: UUID) -> VendorOnboardingState | None:
    with runtime.pool.connection() as conn:
        application = VendorRepository(conn).get_application(application_id)
    if application is None:
        return None
    values = runtime.graph.get_state(_config(application["thread_id"])).values
    return VendorOnboardingState.model_validate(values) if values else None


def resume_workflow(runtime: DurableWorkflow, application_id: UUID) -> VendorOnboardingState | None:
    """Continue pending checkpoint tasks after a restart; completed runs are read-only."""
    with runtime.pool.connection() as conn:
        repo = VendorRepository(conn)
        application = repo.get_application(application_id)
        run = repo.get_run(application["current_run_id"]) if application else None
    if application is None:
        return None
    config = _config(application["thread_id"])
    if run and run["status"] == RunStatus.RUNNING.value:
        with tracing_context(enabled=False):
            runtime.graph.invoke(None, config=config, context=WorkflowContext(runtime.storage))
    values = runtime.graph.get_state(config).values
    return VendorOnboardingState.model_validate(values) if values else None


def submit_feedback(
    runtime: DurableWorkflow, application_id: UUID, command: FeedbackCommand,
    actor: FeedbackActor, uploads: UploadContext | None = None,
) -> VendorOnboardingState:
    """Authorize and persist one feedback command before resuming the interrupted graph."""
    state = get_workflow_state(runtime, application_id)
    with runtime.pool.connection() as conn:
        existing_feedback = VendorRepository(conn).get_feedback(command.feedback_id)
    if existing_feedback is not None:
        if existing_feedback["application_id"] != application_id:
            raise ValueError("FEEDBACK_IDEMPOTENCY_CONFLICT")
        if existing_feedback["status"] == "PROCESSED":
            return state
    if state is None or state.status != RunStatus.WAITING_FEEDBACK:
        raise ValueError("APPLICATION_NOT_WAITING_FOR_FEEDBACK")
    if command.expected_cycle > runtime.policy.max_feedback_cycles:
        raise ValueError("FEEDBACK_MAX_CYCLES_EXCEEDED")
    if (
        command.expected_cycle >= runtime.policy.max_feedback_cycles
        and actor.role.value != "REVIEWER"
    ):
        raise ValueError("FEEDBACK_REVIEWER_REQUIRED")
    validate_feedback(state, command, actor)
    uploads = uploads or UploadContext()
    updated = command
    if command.action in {FeedbackAction.REPLACE_DOCUMENT, FeedbackAction.ADD_SUPPORTING_EVIDENCE}:
        document = command.document
        data = uploads.pdfs.get(document.document_id)
        if data is None or len(data) != document.byte_size or sha256(data).hexdigest() != document.sha256:
            raise ValueError("FEEDBACK_DOCUMENT_CONTENT_MISMATCH")
        version = 1 + max(
            (item.version for item in state.documents if item.expected_type == document.expected_type),
            default=0,
        )
        key = document_object_key(str(application_id), str(document.document_id), version, document.sha256)
        runtime.storage.put(key, data, document.sha256)
        document = document.model_copy(update={"version": version, "storage_path": key})
        updated = command.model_copy(update={"document": document})

    with runtime.pool.connection() as conn:
        repo = VendorRepository(conn)
        application = repo.get_application(application_id)
        if application is None or application["feedback_cycle"] != command.expected_cycle:
            raise ValueError("FEEDBACK_STALE_CYCLE")
        if updated.document:
            if updated.action == FeedbackAction.REPLACE_DOCUMENT:
                conn.execute(
                    """UPDATE documents SET active=false WHERE application_id=%s
                       AND expected_type=%s AND active""",
                    (application_id, updated.document.expected_type.value),
                )
            repo.add_document(
                state.submission_id, updated.document, application_id=application_id,
                storage_backend=runtime.storage.backend_name,
            )
        if existing_feedback is None and not repo.record_feedback(state.run_id, updated, actor):
            raise ValueError("FEEDBACK_IDEMPOTENCY_CONFLICT")

    config = _config(state.thread_id)
    with tracing_context(enabled=False):
        output = runtime.graph.invoke(
            Command(resume=updated.model_dump(mode="python")), config=config,
            context=WorkflowContext(runtime.storage),
        )
    return VendorOnboardingState.model_validate(output or runtime.graph.get_state(config).values)
