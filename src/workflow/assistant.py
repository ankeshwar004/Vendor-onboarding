import json
from pathlib import Path
from typing import Annotated, TypedDict
from uuid import UUID

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from langsmith import tracing_context
from openai import OpenAIError
from pydantic import BaseModel, ConfigDict, Field

from src.models.schemas import (
    AssistantTurnResponse, ChatRole, Decision, DocumentType, FeedbackAction,
    FeedbackActor, PendingAssistantAction, RunStatus,
)
from src.services.assistant import AssistantService, redact_chat_text
from src.settings import OpenRouterSettings
from src.workflow.graph import DurableWorkflow

_BASE_URL = "https://openrouter.ai/api/v1"
_CONFIRM_WORDS = ("confirm", "yes", "proceed", "go ahead", "approve escalation", "do it")


class AssistantState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    application_id: str
    actor_id: str
    actor_role: str


class _ApplicationIdInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: UUID


class _ProposeFieldUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: UUID
    issue_id: UUID
    field_name: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=300)


class _RequestDocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: UUID
    issue_id: UUID
    document_type: DocumentType
    reason: str = Field(default="", max_length=300)


class _SubmitFeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: UUID
    issue_id: UUID
    action: FeedbackAction
    expected_cycle: int = Field(ge=0)
    confirmed: bool = False
    rationale: str = Field(default="", max_length=500)


class _RequestReverificationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: UUID
    issue_id: UUID
    confirmed: bool = False
    rationale: str = Field(default="", max_length=500)


class _EscalateToReviewerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    application_id: UUID
    issue_id: UUID
    confirmed: bool = False
    rationale: str = Field(default="", max_length=500)


def _safe_tool_call(fn) -> str:
    try:
        return json.dumps(fn(), ensure_ascii=False)
    except PermissionError as exc:
        return json.dumps({
            "ok": False,
            "error_code": str(exc),
            "message": "Access to another application is forbidden.",
        })
    except ValueError as exc:
        return json.dumps({
            "ok": False,
            "error_code": str(exc),
            "message": f"Action could not be completed: {exc}",
        })


def build_assistant_tools(
    service: AssistantService, *, allow_confirmed_mutation: bool = True,
) -> list[BaseTool]:
    """Create structured, application-scoped tools backed by AssistantService."""

    @tool("get_application_status", args_schema=_ApplicationIdInput)
    def get_application_status_tool(application_id: UUID) -> str:
        """Read current onboarding application, run, decision, and masked vendor summary."""
        return _safe_tool_call(lambda: service.get_application_status(application_id))

    @tool("get_pending_issues", args_schema=_ApplicationIdInput)
    def get_pending_issues_tool(application_id: UUID) -> str:
        """List open or escalated pending issues and allowed actions for this application."""
        return _safe_tool_call(lambda: service.get_pending_issues(application_id))

    @tool("get_document_status", args_schema=_ApplicationIdInput)
    def get_document_status_tool(application_id: UUID) -> str:
        """List uploaded document slots, detected classifications, and version status."""
        return _safe_tool_call(lambda: service.get_document_status(application_id))

    @tool("get_decision_explanation", args_schema=_ApplicationIdInput)
    def get_decision_explanation_tool(application_id: UUID) -> str:
        """Explain persisted decision, policy version, reason codes, and masked check results."""
        return _safe_tool_call(lambda: service.get_decision_explanation(application_id))

    @tool("propose_field_update", args_schema=_ProposeFieldUpdateInput)
    def propose_field_update_tool(
        application_id: UUID, issue_id: UUID, field_name: str, reason: str = "",
    ) -> str:
        """Request opening the secure UI correction form for a specific pending issue field."""
        return _safe_tool_call(
            lambda: service.propose_field_update(application_id, issue_id, field_name, reason)
        )

    @tool("request_document", args_schema=_RequestDocumentInput)
    def request_document_tool(
        application_id: UUID, issue_id: UUID, document_type: DocumentType, reason: str = "",
    ) -> str:
        """Request opening the secure UI PDF uploader for a replacement supporting document."""
        return _safe_tool_call(
            lambda: service.request_document(application_id, issue_id, document_type, reason)
        )

    @tool("submit_feedback", args_schema=_SubmitFeedbackInput)
    def submit_feedback_tool(
        application_id: UUID, issue_id: UUID, action: FeedbackAction, expected_cycle: int,
        confirmed: bool = False, rationale: str = "",
    ) -> str:
        """Submit validated non-sensitive feedback after explicit user confirmation."""
        effective_confirmed = confirmed and allow_confirmed_mutation
        return _safe_tool_call(
            lambda: service.submit_feedback(
                application_id, issue_id, action, expected_cycle,
                confirmed=effective_confirmed, rationale=rationale,
            )
        )

    @tool("request_reverification", args_schema=_RequestReverificationInput)
    def request_reverification_tool(
        application_id: UUID, issue_id: UUID, confirmed: bool = False, rationale: str = "",
    ) -> str:
        """Trigger re-verification or guide the user to required correction controls."""
        effective_confirmed = confirmed and allow_confirmed_mutation
        return _safe_tool_call(
            lambda: service.request_reverification(
                application_id, issue_id, confirmed=effective_confirmed, rationale=rationale,
            )
        )

    @tool("escalate_to_reviewer", args_schema=_EscalateToReviewerInput)
    def escalate_to_reviewer_tool(
        application_id: UUID, issue_id: UUID, confirmed: bool = False, rationale: str = "",
    ) -> str:
        """Escalate an unresolved pending issue to an authorized reviewer after confirmation."""
        effective_confirmed = confirmed and allow_confirmed_mutation
        return _safe_tool_call(
            lambda: service.escalate_to_reviewer(
                application_id, issue_id, confirmed=effective_confirmed, rationale=rationale,
            )
        )

    return [
        get_application_status_tool,
        get_pending_issues_tool,
        get_document_status_tool,
        get_decision_explanation_tool,
        propose_field_update_tool,
        request_document_tool,
        submit_feedback_tool,
        request_reverification_tool,
        escalate_to_reviewer_tool,
    ]


def _load_system_prompt(actor: FeedbackActor) -> str:
    prompt_path = Path(__file__).resolve().parents[1] / "prompts" / "assistant_system.txt"
    base = prompt_path.read_text(encoding="utf-8").strip()
    return (
        f"{base}\n\nAuthorized session context:\n"
        f"- application_id: {actor.application_id}\n"
        f"- actor_role: {actor.role.value}\n"
    )


def _create_openrouter_chat_model(provider: OpenRouterSettings) -> BaseChatModel | None:
    if not provider.configured:
        return None
    return ChatOpenAI(
        model=provider.model.strip(),
        api_key=provider.api_key.get_secret_value().strip(),
        base_url=_BASE_URL,
        use_responses_api=False,
        timeout=provider.timeout_seconds,
        max_tokens=1200,
        max_retries=0,
    )


def build_assistant_graph(
    service: AssistantService, provider: OpenRouterSettings, *,
    chat_model: BaseChatModel | None = None, allow_confirmed_mutation: bool = True,
):
    """Build a LangGraph tool-calling conversational agent separate from onboarding state."""
    tools = build_assistant_tools(service, allow_confirmed_mutation=allow_confirmed_mutation)
    model = chat_model or _create_openrouter_chat_model(provider)
    if model is None:
        return None
    bound_model = model.bind_tools(tools)
    system_prompt = _load_system_prompt(service.actor)

    def call_model(state: AssistantState) -> dict:
        prompt_messages: list[AnyMessage] = [SystemMessage(content=system_prompt), *state["messages"]]
        try:
            with tracing_context(enabled=False):
                response = bound_model.invoke(prompt_messages)
        except (OpenAIError, ValueError, RuntimeError, TimeoutError):
            return {
                "messages": [AIMessage(
                    content=(
                        "The conversational model is temporarily unavailable. "
                        "Use the persisted status, issue list, and secure correction controls below."
                    )
                )]
            }
        return {"messages": [response]}

    builder = StateGraph(AssistantState)
    builder.add_node("agent", call_model)
    builder.add_node("tools", ToolNode(tools))
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: END})
    builder.add_edge("tools", "agent")
    return builder.compile()


def _has_prior_confirmation_prompt(history: list[dict], user_message: str) -> bool:
    last_assistant = next(
        (item for item in reversed(history) if item["role"] == ChatRole.ASSISTANT.value), None,
    )
    if not last_assistant:
        return False
    pending = (last_assistant.get("safe_metadata") or {}).get("pending_action")
    if not pending:
        return False
    lowered = user_message.lower()
    return any(word in lowered for word in _CONFIRM_WORDS)


def _deterministic_unconfigured_reply(service: AssistantService, application_id: UUID) -> tuple[str, PendingAssistantAction | None]:
    status = service.get_application_status(application_id)
    issues = service.get_pending_issues(application_id)
    lines = [
        "Conversational LLM responses are unavailable because OpenRouter is not configured.",
        (
            f"Current status for application {application_id}: "
            f"application={status['application_status']}, decision={status['decision'] or 'N/A'}, "
            f"cycle={status['feedback_cycle']}."
        ),
    ]
    pending_action = None
    if issues["issues"]:
        first = issues["issues"][0]
        lines.append(f"Open issue: {first['issue_code']} — {first['required_action']}")
        if first["affected_field"]:
            proposed = service.propose_field_update(
                application_id, UUID(first["issue_id"]), first["affected_field"], first["reason"],
            )
            pending_action = PendingAssistantAction.model_validate(proposed["pending_action"])
    lines.append(status["verification_boundary"])
    return "\n".join(lines), pending_action


def run_assistant_turn(
    runtime: DurableWorkflow, actor: FeedbackActor, user_message: str, *,
    provider: OpenRouterSettings | None = None, chat_model: BaseChatModel | None = None,
    confirmation_granted: bool = False,
) -> AssistantTurnResponse:
    """Persist a redacted user turn, run the scoped LangGraph assistant, and persist the reply."""
    service = AssistantService(runtime, actor)
    history = service.list_messages(limit=20)
    allow_confirmed = confirmation_granted or _has_prior_confirmation_prompt(history, user_message)
    user_record = service.record_message(ChatRole.USER, user_message)

    effective_provider = provider or runtime.provider
    graph = build_assistant_graph(
        service, effective_provider, chat_model=chat_model,
        allow_confirmed_mutation=allow_confirmed,
    )
    if graph is None:
        reply, pending_action = _deterministic_unconfigured_reply(service, actor.application_id)
        service.record_message(
            ChatRole.ASSISTANT, reply,
            safe_metadata={
                "pending_action": pending_action.model_dump(mode="json") if pending_action else None,
                "tool_names_used": [],
            },
        )
        return AssistantTurnResponse(
            application_id=actor.application_id, reply=reply, pending_action=pending_action,
        )

    messages: list[AnyMessage] = []
    for item in history:
        if item["role"] == ChatRole.USER.value:
            messages.append(HumanMessage(content=item["redacted_content"]))
        elif item["role"] == ChatRole.ASSISTANT.value:
            messages.append(AIMessage(content=item["redacted_content"]))
    messages.append(HumanMessage(content=user_record.redacted_content))

    result = graph.invoke(
        {
            "messages": messages,
            "application_id": str(actor.application_id),
            "actor_id": actor.actor_id,
            "actor_role": actor.role.value,
        },
        config={"recursion_limit": 8},
    )

    new_messages = result["messages"][len(messages):]
    tool_names: list[str] = []
    pending_action: PendingAssistantAction | None = None
    resumed_status: RunStatus | None = None
    resumed_decision: Decision | None = None
    for message in new_messages:
        if isinstance(message, ToolMessage):
            if message.name and message.name not in tool_names:
                tool_names.append(message.name)
            try:
                payload = json.loads(str(message.content))
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                if payload.get("pending_action"):
                    pending_action = PendingAssistantAction.model_validate(payload["pending_action"])
                if payload.get("run_status"):
                    resumed_status = RunStatus(payload["run_status"])
                if payload.get("decision"):
                    resumed_decision = Decision(payload["decision"])

    final_ai = next(
        (msg for msg in reversed(new_messages) if isinstance(msg, AIMessage) and str(msg.content).strip()),
        None,
    )
    reply = redact_chat_text(
        str(final_ai.content) if final_ai else "No response was generated."
    )
    service.record_message(
        ChatRole.ASSISTANT, reply,
        safe_metadata={
            "tool_names_used": tool_names,
            "pending_action": pending_action.model_dump(mode="json") if pending_action else None,
        },
    )
    return AssistantTurnResponse(
        application_id=actor.application_id,
        reply=reply,
        pending_action=pending_action,
        tool_names_used=tool_names,
        resumed_run_status=resumed_status,
        resumed_decision=resumed_decision,
    )
