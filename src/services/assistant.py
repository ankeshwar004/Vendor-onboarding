import logging
import re
from uuid import UUID, uuid4

from src.database.repository import VendorRepository
from src.models.schemas import (
    AssistantActionType, ChatMessageRecord, ChatRole, DocumentType, FeedbackAction,
    FeedbackActor, FeedbackCommand, PendingAssistantAction, PendingIssueType,
    ResponsibleActor,
)
from src.services.resolution import _EDITABLE_FIELDS, allowed_feedback_actions
from src.services.validation import REQUIRED_DOCUMENTS
from src.workflow.graph import DurableWorkflow, submit_feedback as resume_with_feedback
from src.workflow.nodes import UploadContext

_LOGGER = logging.getLogger(__name__)
_VERIFICATION_BOUNDARY = (
    "Checks verify internal consistency, document excerpts, and internal records only; "
    "they do not verify records with government agencies or banks."
)
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_GSTIN_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", re.IGNORECASE)
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.IGNORECASE)
_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9][0-9]{9}(?!\d)")
_ACCOUNT_RE = re.compile(r"(?<!\d)(?:\d[\s-]?){9,18}(?!\d)")


def redact_chat_text(text: str) -> str:
    """Mask sensitive tax, banking, and contact identifiers while keeping UUIDs intact."""
    placeholders: dict[str, str] = {}

    def _stash_uuid(match: re.Match[str]) -> str:
        token = f"__UUID_TOKEN_{len(placeholders)}__"
        placeholders[token] = match.group(0)
        return token

    sanitized = _UUID_RE.sub(_stash_uuid, text)
    sanitized = _GSTIN_RE.sub("[REDACTED_GSTIN]", sanitized)
    sanitized = _PAN_RE.sub("[REDACTED_PAN]", sanitized)
    sanitized = _IFSC_RE.sub("[REDACTED_IFSC]", sanitized)
    sanitized = _EMAIL_RE.sub("[REDACTED_EMAIL]", sanitized)
    sanitized = _PHONE_RE.sub("[REDACTED_PHONE]", sanitized)
    sanitized = _ACCOUNT_RE.sub("[REDACTED_ACCOUNT]", sanitized)
    for token, value in placeholders.items():
        sanitized = sanitized.replace(token, value)
    return sanitized


def issue_document_slot(issue: dict) -> DocumentType | None:
    code = str(issue.get("issue_code") or "")
    for item in REQUIRED_DOCUMENTS:
        if item.value in code:
            return item
    prefixes = {
        "PAN_": DocumentType.PAN_DOCUMENT,
        "GST_": DocumentType.GST_CERTIFICATE,
        "LEGAL_NAME_MATCH_PAN": DocumentType.PAN_DOCUMENT,
        "LEGAL_NAME_MATCH_GST": DocumentType.GST_CERTIFICATE,
        "BANK_": DocumentType.BANK_PROOF,
        "ACCOUNT_": DocumentType.BANK_PROOF,
        "IFSC_": DocumentType.BANK_PROOF,
    }
    return next((slot for prefix, slot in prefixes.items() if code.startswith(prefix)), None)


class AssistantService:
    """Application-scoped, deterministic service facade backing assistant tools and UI."""

    def __init__(self, runtime: DurableWorkflow, actor: FeedbackActor) -> None:
        self.runtime = runtime
        self.actor = actor

    def _authorize_application(self, application_id: UUID) -> None:
        if application_id != self.actor.application_id:
            _LOGGER.warning(
                "event=ASSISTANT_ACCESS_DENIED application_id=%s actor_role=%s",
                self.actor.application_id, self.actor.role.value,
            )
            raise PermissionError("APPLICATION_ACCESS_FORBIDDEN")

    def _load_open_issue(self, application_id: UUID, issue_id: UUID) -> dict:
        self._authorize_application(application_id)
        with self.runtime.pool.connection() as conn:
            issues = VendorRepository(conn).list_open_issues(application_id)
        issue = next((item for item in issues if item["id"] == issue_id), None)
        if issue is None:
            raise ValueError("FEEDBACK_ISSUE_NOT_OPEN")
        return issue

    def record_message(
        self, role: ChatRole, content: str, *, message_id: UUID | None = None,
        tool_name: str | None = None, safe_metadata: dict | None = None,
    ) -> ChatMessageRecord:
        redacted = redact_chat_text(content)[:4000]
        record = ChatMessageRecord(
            message_id=message_id or uuid4(),
            application_id=self.actor.application_id,
            actor_id=self.actor.actor_id,
            role=role,
            redacted_content=redacted,
            tool_name=tool_name,
            safe_metadata=safe_metadata or {},
        )
        with self.runtime.pool.connection() as conn:
            VendorRepository(conn).add_chat_message(
                record.message_id,
                record.application_id,
                actor_id=record.actor_id,
                role=record.role.value,
                redacted_content=record.redacted_content,
                tool_name=record.tool_name,
                safe_metadata=record.safe_metadata,
            )
        return record

    def list_messages(self, limit: int = 50) -> list[dict]:
        with self.runtime.pool.connection() as conn:
            return VendorRepository(conn).list_chat_messages(self.actor.application_id, limit=limit)

    def get_application_status(self, application_id: UUID) -> dict:
        self._authorize_application(application_id)
        with self.runtime.pool.connection() as conn:
            overview = VendorRepository(conn).get_application_overview(application_id)
        if overview is None:
            raise ValueError("APPLICATION_NOT_FOUND")
        return {
            "ok": True,
            "application_id": str(overview["application_id"]),
            "current_run_id": str(overview["current_run_id"]) if overview["current_run_id"] else None,
            "application_status": overview["application_status"],
            "run_status": overview["run_status"],
            "current_stage": overview["current_stage"],
            "feedback_cycle": overview["feedback_cycle"],
            "max_feedback_cycles": self.runtime.policy.max_feedback_cycles,
            "decision": overview["decision"],
            "decision_summary": overview["decision_summary"],
            "policy_version": overview["policy_version"],
            "error_code": overview["error_code"],
            "legal_name": overview["legal_name"],
            "pan_masked": overview["pan_masked"],
            "gstin_masked": overview["gstin_masked"],
            "account_last4": overview["account_last4"],
            "verification_boundary": _VERIFICATION_BOUNDARY,
        }

    def get_pending_issues(self, application_id: UUID) -> dict:
        self._authorize_application(application_id)
        with self.runtime.pool.connection() as conn:
            repo = VendorRepository(conn)
            overview = repo.get_application_overview(application_id)
            if overview is None:
                raise ValueError("APPLICATION_NOT_FOUND")
            issues = repo.list_open_issues(application_id)
        serialized = []
        for item in issues:
            issue_type = PendingIssueType(item["issue_type"])
            actions = allowed_feedback_actions(issue_type, self.actor.role)
            serialized.append({
                "issue_id": str(item["id"]),
                "issue_type": issue_type.value,
                "issue_code": item["issue_code"],
                "affected_field": item["affected_field"],
                "related_document_id": str(item["related_document_id"]) if item["related_document_id"] else None,
                "reason": redact_chat_text(item["reason"]),
                "required_action": redact_chat_text(item["required_action"]),
                "resolution_status": item["resolution_status"],
                "responsible_actor": item["responsible_actor"],
                "feedback_cycle": item["feedback_cycle"],
                "allowed_actions": [action.value for action in actions],
            })
        return {
            "ok": True,
            "application_id": str(application_id),
            "feedback_cycle": overview["feedback_cycle"],
            "open_issue_count": len(serialized),
            "issues": serialized,
        }

    def get_document_status(self, application_id: UUID) -> dict:
        self._authorize_application(application_id)
        with self.runtime.pool.connection() as conn:
            repo = VendorRepository(conn)
            if repo.get_application(application_id) is None:
                raise ValueError("APPLICATION_NOT_FOUND")
            documents = repo.list_application_documents(application_id)
        return {
            "ok": True,
            "application_id": str(application_id),
            "documents": [
                {
                    "document_id": str(doc["id"]),
                    "expected_type": doc["expected_type"],
                    "classified_type": doc["classified_type"],
                    "version": doc["version"],
                    "active": doc["active"],
                    "extraction_status": doc["extraction_status"],
                    "classification_confidence": doc["classification_confidence"],
                    "page_count": doc["page_count"],
                }
                for doc in documents
            ],
        }

    def get_decision_explanation(self, application_id: UUID) -> dict:
        self._authorize_application(application_id)
        with self.runtime.pool.connection() as conn:
            repo = VendorRepository(conn)
            overview = repo.get_application_overview(application_id)
            if overview is None:
                raise ValueError("APPLICATION_NOT_FOUND")
            checks = (
                repo.list_application_checks(overview["current_run_id"])
                if overview["current_run_id"]
                else []
            )
        return {
            "ok": True,
            "application_id": str(application_id),
            "decision": overview["decision"],
            "decision_summary": overview["decision_summary"],
            "policy_version": overview["policy_version"],
            "reason_codes": overview["reason_codes"] or [],
            "corrective_actions": overview["corrective_actions"] or [],
            "checks": [
                {
                    "check_code": check["check_code"],
                    "status": check["status"],
                    "severity": check["severity"],
                    "message": redact_chat_text(check["message"]),
                    "submitted_value_masked": check["submitted_value_masked"],
                    "extracted_value_masked": check["extracted_value_masked"],
                    "similarity_score": check["similarity_score"],
                    "page_number": check["page_number"],
                    "evidence_excerpt": check["evidence_excerpt"],
                }
                for check in checks
            ],
            "verification_boundary": _VERIFICATION_BOUNDARY,
        }

    def propose_field_update(
        self, application_id: UUID, issue_id: UUID, field_name: str, reason: str = "",
    ) -> dict:
        issue = self._load_open_issue(application_id, issue_id)
        if field_name not in _EDITABLE_FIELDS:
            raise ValueError("FEEDBACK_FIELDS_INVALID")
        issue_type = PendingIssueType(issue["issue_type"])
        if FeedbackAction.CORRECT_INFORMATION not in allowed_feedback_actions(issue_type, self.actor.role):
            raise ValueError("FEEDBACK_ACTION_NOT_ALLOWED")
        if self.actor.role == ResponsibleActor.VENDOR and issue["responsible_actor"] == ResponsibleActor.REVIEWER.value:
            raise ValueError("FEEDBACK_ACTOR_FORBIDDEN")

        action = PendingAssistantAction(
            action_id=uuid4(),
            action_type=AssistantActionType.OPEN_CORRECTION_FORM,
            application_id=application_id,
            issue_id=issue_id,
            expected_cycle=issue["feedback_cycle"],
            field_name=field_name,
            feedback_action=FeedbackAction.CORRECT_INFORMATION,
            rationale=redact_chat_text(reason)[:500],
            summary=(
                f"Open the secure form to update '{field_name}' for issue "
                f"{issue['issue_code']} (cycle {issue['feedback_cycle']})."
            ),
            requires_confirmation=True,
        )
        return {
            "ok": True,
            "status": "ACTION_REQUIRED",
            "message": "Sensitive values must be submitted through the secure correction form, not in chat.",
            "pending_action": action.model_dump(mode="json"),
        }

    def request_document(
        self, application_id: UUID, issue_id: UUID, document_type: DocumentType, reason: str = "",
    ) -> dict:
        issue = self._load_open_issue(application_id, issue_id)
        if document_type not in REQUIRED_DOCUMENTS:
            raise ValueError("FEEDBACK_DOCUMENT_REQUIRED")
        issue_type = PendingIssueType(issue["issue_type"])
        if FeedbackAction.REPLACE_DOCUMENT not in allowed_feedback_actions(issue_type, self.actor.role):
            raise ValueError("FEEDBACK_ACTION_NOT_ALLOWED")
        if self.actor.role == ResponsibleActor.VENDOR and issue["responsible_actor"] == ResponsibleActor.REVIEWER.value:
            raise ValueError("FEEDBACK_ACTOR_FORBIDDEN")

        action = PendingAssistantAction(
            action_id=uuid4(),
            action_type=AssistantActionType.OPEN_DOCUMENT_UPLOAD,
            application_id=application_id,
            issue_id=issue_id,
            expected_cycle=issue["feedback_cycle"],
            document_type=document_type,
            feedback_action=FeedbackAction.REPLACE_DOCUMENT,
            rationale=redact_chat_text(reason)[:500],
            summary=(
                f"Upload a replacement {document_type.value} PDF for issue "
                f"{issue['issue_code']} (cycle {issue['feedback_cycle']})."
            ),
            requires_confirmation=True,
        )
        return {
            "ok": True,
            "status": "ACTION_REQUIRED",
            "message": "Upload the replacement PDF using the secure document upload control.",
            "pending_action": action.model_dump(mode="json"),
        }

    def submit_feedback(
        self, application_id: UUID, issue_id: UUID, action: FeedbackAction,
        expected_cycle: int, *, confirmed: bool = False, rationale: str = "",
        field_updates: dict[str, str] | None = None, document=None,
        uploads: UploadContext | None = None, feedback_id: UUID | None = None,
    ) -> dict:
        issue = self._load_open_issue(application_id, issue_id)
        if expected_cycle != issue["feedback_cycle"]:
            raise ValueError("FEEDBACK_STALE_CYCLE")
        issue_type = PendingIssueType(issue["issue_type"])
        if action not in allowed_feedback_actions(issue_type, self.actor.role):
            raise ValueError("FEEDBACK_ACTION_NOT_ALLOWED")
        if self.actor.role == ResponsibleActor.VENDOR and issue["responsible_actor"] == ResponsibleActor.REVIEWER.value:
            raise ValueError("FEEDBACK_ACTOR_FORBIDDEN")

        if action == FeedbackAction.CORRECT_INFORMATION and not field_updates:
            field_name = issue["affected_field"] if issue["affected_field"] in _EDITABLE_FIELDS else "legal_name"
            return self.propose_field_update(application_id, issue_id, field_name, rationale)
        if action in {FeedbackAction.REPLACE_DOCUMENT, FeedbackAction.ADD_SUPPORTING_EVIDENCE} and document is None:
            slot = issue_document_slot(issue) or DocumentType.BANK_PROOF
            return self.request_document(application_id, issue_id, slot, rationale)

        if not confirmed:
            pending = PendingAssistantAction(
                action_id=uuid4(),
                action_type=AssistantActionType.CONFIRM_FEEDBACK,
                application_id=application_id,
                issue_id=issue_id,
                expected_cycle=expected_cycle,
                feedback_action=action,
                rationale=redact_chat_text(rationale)[:500],
                summary=f"Confirm submitting {action.value} for issue {issue['issue_code']} (cycle {expected_cycle}).",
                requires_confirmation=True,
            )
            return {
                "ok": True,
                "status": "CONFIRMATION_REQUIRED",
                "message": "Explicit user confirmation is required before submitting feedback.",
                "pending_action": pending.model_dump(mode="json"),
            }

        command = FeedbackCommand(
            feedback_id=feedback_id or uuid4(),
            issue_id=issue_id,
            expected_cycle=expected_cycle,
            action=action,
            field_updates=field_updates or {},
            document=document,
            rationale=redact_chat_text(rationale)[:500],
        )
        state = resume_with_feedback(self.runtime, application_id, command, self.actor, uploads)
        return {
            "ok": True,
            "status": "SUBMITTED",
            "application_id": str(application_id),
            "feedback_id": str(command.feedback_id),
            "run_status": state.status.value if state.status else None,
            "decision": state.decision.decision.value if state.decision else None,
            "feedback_cycle": state.feedback_cycle,
            "open_issue_count": len(state.pending_issues),
        }

    def request_reverification(
        self, application_id: UUID, issue_id: UUID, *, confirmed: bool = False,
        rationale: str = "", field_updates: dict[str, str] | None = None,
        document=None, uploads: UploadContext | None = None,
    ) -> dict:
        issue = self._load_open_issue(application_id, issue_id)
        if field_updates:
            return self.submit_feedback(
                application_id, issue_id, FeedbackAction.CORRECT_INFORMATION,
                issue["feedback_cycle"], confirmed=confirmed, rationale=rationale,
                field_updates=field_updates,
            )
        if document is not None:
            return self.submit_feedback(
                application_id, issue_id, FeedbackAction.REPLACE_DOCUMENT,
                issue["feedback_cycle"], confirmed=confirmed, rationale=rationale,
                document=document, uploads=uploads,
            )
        issue_type = PendingIssueType(issue["issue_type"])
        actions = allowed_feedback_actions(issue_type, self.actor.role)
        if issue_type in {PendingIssueType.MISSING_DOCUMENT, PendingIssueType.LOW_CONFIDENCE_EXTRACTION}:
            slot = issue_document_slot(issue)
            if slot is not None and FeedbackAction.REPLACE_DOCUMENT in actions:
                return self.request_document(application_id, issue_id, slot, rationale)
        if issue["affected_field"] in _EDITABLE_FIELDS and FeedbackAction.CORRECT_INFORMATION in actions:
            return self.propose_field_update(application_id, issue_id, issue["affected_field"], rationale)
        if not confirmed:
            pending = PendingAssistantAction(
                action_id=uuid4(),
                action_type=AssistantActionType.CONFIRM_REVERIFICATION,
                application_id=application_id,
                issue_id=issue_id,
                expected_cycle=issue["feedback_cycle"],
                feedback_action=FeedbackAction.REQUEST_HUMAN_REVIEW,
                rationale=redact_chat_text(rationale)[:500],
                summary=f"Confirm requesting re-verification/review for issue {issue['issue_code']}.",
                requires_confirmation=True,
            )
            return {
                "ok": True,
                "status": "CONFIRMATION_REQUIRED",
                "message": "Confirm whether you want to trigger re-verification for this issue.",
                "pending_action": pending.model_dump(mode="json"),
            }
        return self.submit_feedback(
            application_id, issue_id, FeedbackAction.REQUEST_HUMAN_REVIEW,
            issue["feedback_cycle"], confirmed=True, rationale=rationale,
        )

    def escalate_to_reviewer(
        self, application_id: UUID, issue_id: UUID, *, confirmed: bool = False,
        rationale: str = "", feedback_id: UUID | None = None,
    ) -> dict:
        issue = self._load_open_issue(application_id, issue_id)
        issue_type = PendingIssueType(issue["issue_type"])
        if FeedbackAction.REQUEST_HUMAN_REVIEW not in allowed_feedback_actions(issue_type, self.actor.role):
            raise ValueError("FEEDBACK_ACTION_NOT_ALLOWED")
        if issue["feedback_cycle"] >= self.runtime.policy.max_feedback_cycles:
            raise ValueError("FEEDBACK_MAX_CYCLES_EXCEEDED")
        if not confirmed:
            pending = PendingAssistantAction(
                action_id=uuid4(),
                action_type=AssistantActionType.CONFIRM_ESCALATION,
                application_id=application_id,
                issue_id=issue_id,
                expected_cycle=issue["feedback_cycle"],
                feedback_action=FeedbackAction.REQUEST_HUMAN_REVIEW,
                rationale=redact_chat_text(rationale)[:500],
                summary=f"Confirm escalating issue {issue['issue_code']} to an authorized reviewer.",
                requires_confirmation=True,
            )
            return {
                "ok": True,
                "status": "CONFIRMATION_REQUIRED",
                "message": "Explicit user confirmation is required before escalating to a reviewer.",
                "pending_action": pending.model_dump(mode="json"),
            }
        return self.submit_feedback(
            application_id, issue_id, FeedbackAction.REQUEST_HUMAN_REVIEW,
            issue["feedback_cycle"], confirmed=True, rationale=rationale,
            feedback_id=feedback_id,
        )
