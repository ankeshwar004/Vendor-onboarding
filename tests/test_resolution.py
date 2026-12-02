from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from src.models.schemas import (
    CheckResult, CheckStatus, FeedbackAction, FeedbackActor, FeedbackCommand,
    IssueResolutionStatus, PendingIssue, PendingIssueType, ResponsibleActor,
    RunStatus, Severity, VendorSubmissionInput,
)
from src.models.state import VendorOnboardingState
from src.services.resolution import (
    affected_check_codes, apply_feedback, plan_pending_issues, validate_feedback,
)
from src.settings import load_policy
from src.workflow.graph import _wait_feedback


def _state(*, cycle=0):
    application_id = uuid4()
    issue = PendingIssue(
        issue_id=uuid4(), issue_type=PendingIssueType.FIELD_MISMATCH,
        issue_code="PAN_DOC_MATCH", affected_field="pan",
        reason="PAN values conflict.", required_action="Correct the PAN or document.",
        responsible_actor=ResponsibleActor.VENDOR, feedback_cycle=cycle,
    )
    return VendorOnboardingState(
        application_id=application_id, input=VendorSubmissionInput(pan="ABCDE1234F"),
        status=RunStatus.WAITING_FEEDBACK, feedback_cycle=cycle, pending_issues=[issue],
    )


def _command(state, **updates):
    values = {
        "feedback_id": uuid4(), "issue_id": state.pending_issues[0].issue_id,
        "expected_cycle": state.feedback_cycle, "action": FeedbackAction.CORRECT_INFORMATION,
        "field_updates": {"pan": "AAAAA1111A"},
    }
    values.update(updates)
    return FeedbackCommand(**values)


def test_pending_issue_planner_classifies_conflict_and_manual_cycle():
    state = _state(cycle=0)
    state.pending_issues = []
    state.check_results = [CheckResult(
        check_code="PAN_DOC_MATCH", status=CheckStatus.FAIL, severity=Severity.PENDING,
        message="Conflicting PAN evidence requires correction.",
    )]
    issues = plan_pending_issues(state, load_policy())
    assert issues[0].issue_type == PendingIssueType.CONFLICTING_EXTRACTION_EVIDENCE
    assert issues[0].responsible_actor == ResponsibleActor.VENDOR

    state.feedback_cycle = load_policy().max_feedback_cycles
    issues = plan_pending_issues(state, load_policy())
    assert issues[0].issue_type == PendingIssueType.MANUAL_REVIEWER_REQUIRED
    assert issues[0].responsible_actor == ResponsibleActor.REVIEWER


def test_feedback_authorization_staleness_and_duplicate_issue_state():
    state = _state(cycle=1)
    vendor = FeedbackActor(
        actor_id="vendor", role=ResponsibleActor.VENDOR,
        application_id=state.application_id,
    )
    assert validate_feedback(state, _command(state), vendor) == state.pending_issues[0]
    with pytest.raises(ValueError, match="STALE"):
        validate_feedback(state, _command(state, expected_cycle=0), vendor)

    state.pending_issues[0].resolution_status = IssueResolutionStatus.RESOLVED
    with pytest.raises(ValueError, match="NOT_OPEN"):
        validate_feedback(state, _command(state), vendor)


def test_reviewer_action_requires_reviewer_role():
    state = _state()
    command = _command(
        state, action=FeedbackAction.REVIEWER_DECISION, field_updates={},
        reviewer_resolution="CONFIRM_EVIDENCE",
    )
    vendor = FeedbackActor(
        actor_id="vendor", role=ResponsibleActor.VENDOR,
        application_id=state.application_id,
    )
    with pytest.raises(ValueError, match="REVIEWER_REQUIRED"):
        validate_feedback(state, command, vendor)


def test_correction_marks_only_dependent_checks_dirty():
    state = _state()
    update = apply_feedback(state, _command(state))
    assert update["input"].pan == "AAAAA1111A"
    assert update["feedback_cycle"] == 1
    assert update["dirty_fields"] == ["pan"]
    affected = affected_check_codes(state, update["dirty_fields"], [])
    assert {"FORM_VALIDATION", "PAN_DOC_MATCH", "DUPLICATE_PAN"} <= affected
    assert "ACCOUNT_DOC_MATCH" not in affected


def test_interrupt_can_resume_with_structured_feedback_multiple_cycles():
    saver = InMemorySaver()
    builder = StateGraph(VendorOnboardingState)
    builder.add_node("wait", _wait_feedback)
    builder.add_edge(START, "wait")
    builder.add_edge("wait", END)
    graph = builder.compile(checkpointer=saver)
    config = {"configurable": {"thread_id": str(uuid4())}}
    state = _state()

    first = graph.invoke(state, config=config)
    assert first["status"] == RunStatus.WAITING_FEEDBACK
    assert graph.get_state(config).next == ("wait",)

    command = _command(state)
    resumed = graph.invoke(Command(resume=command.model_dump(mode="python")), config=config)
    assert resumed["feedback"].feedback_id == command.feedback_id
    assert not graph.get_state(config).next
