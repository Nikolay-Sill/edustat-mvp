"""Фиксируем границы выгрузки при заказе и повторно проверяем их при выдаче."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.academic.models import Staff, StudyGroup
from app.auth.access import assignments
from app.core.errors import ProblemException
from app.reporting.models import Filters, Job


def snapshot(db: Session, staff: Staff, filters: Filters) -> dict:
    groups, subjects = set(filters.group_ids), set(filters.subject_ids)
    pairs = None
    if staff.role == "TEACHER":
        pairs = [[g, s] for g, s in db.execute(assignments(staff))
                 if (not groups or g in groups) and (not subjects or s in subjects)]
        available = {g for g, s in pairs}
        if not pairs or groups - available or subjects - {s for g, s in pairs}:
            raise ProblemException(403, "Нет доступа к группе или дисциплине")
        groups = available
    elif not groups:
        groups = set(db.scalars(select(StudyGroup.group_id)))
    return {"selection": filters.model_dump(mode="json"), "groups": sorted(groups),
            "pairs": pairs, "role": staff.role}


def check_owner(db: Session, staff: Staff, job: Job) -> None:
    if staff.staff_id != job.staff_id or staff.role != job.filters.get("role"):
        raise ProblemException(403, "Нет доступа к отчёту")
    if staff.role == "TEACHER":
        current = set(db.execute(assignments(staff)))
        if not job.filters["pairs"] or any(tuple(pair) not in current for pair in job.filters["pairs"]):
            raise ProblemException(403, "Изменились закрепления. Сформируйте отчёт заново")
