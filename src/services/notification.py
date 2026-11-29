from src.models.schemas import DecisionResult


def in_app_message(decision: DecisionResult) -> tuple[str, str]:
    subject = f"Vendor onboarding: {decision.decision.value}"
    lines = [decision.summary, "Reasons: " + ", ".join(decision.reason_codes)]
    if decision.corrective_actions:
        lines.extend(["Next steps:", *(f"- {action}" for action in decision.corrective_actions)])
    return subject, "\n".join(lines)
