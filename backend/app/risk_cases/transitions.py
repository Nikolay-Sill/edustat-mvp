"""Единые правила для API и автоматического закрытия (таблица 4.2)."""

from datetime import UTC, datetime
from typing import Literal

from app.core.errors import ProblemException
from app.risk_cases.models import Case

RiskCaseStatus = Literal["NEW", "IN_PROGRESS", "ESCALATED", "RESOLVED", "FALSE_POSITIVE"]

ALLOWED_TRANSITIONS = {
    "NEW": {"IN_PROGRESS", "FALSE_POSITIVE"},
    "IN_PROGRESS": {"RESOLVED", "ESCALATED", "FALSE_POSITIVE"},
    "ESCALATED": {"RESOLVED"},
    "RESOLVED": set(),
    "FALSE_POSITIVE": set(),
}
OPEN = tuple(status for status, targets in ALLOWED_TRANSITIONS.items() if targets)


def transition(case: Case, target: RiskCaseStatus, *, comment: str | None = None,
               measure: str | None = None) -> None:
    if target not in ALLOWED_TRANSITIONS[case.status]:
        raise ProblemException(409, f"Нельзя перевести случай из {case.status} в {target}")
    decision = case.status == "ESCALATED"
    message = (comment or "").strip()
    if not message and (decision or target in {"ESCALATED", "FALSE_POSITIVE"}):
        reason = "решения деканата" if decision else f"статуса {target}"
        raise ProblemException(400, f"Для {reason} обязателен непустой комментарий")

    if decision:
        case.dean_decision = message
    else:
        if message:
            case.comment = message
        if measure is not None:
            case.measure = measure
    case.status = target
    if target == "IN_PROGRESS":
        case.in_progress_at = datetime.now(UTC)
    if target not in OPEN:
        case.closed_at = datetime.now(UTC)
