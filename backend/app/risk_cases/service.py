"""Связь прогнозов, случаев и уведомлений. Транзакцией управляет вызывающий код."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.academic.models import Staff
from app.notifications.models import Notice
from app.risk_cases.models import Case
from app.risk_cases.transitions import OPEN, transition

TITLES = {
    "RISK_DETECTED": "Обнаружен высокий риск",
    "RISK_ESCALATED": "Случай передан в деканат",
    "RISK_CASE_OVERDUE": "За 14 дней риск не снизился",
}


def notify(db: Session, case: Case, kind: str) -> None:
    recipients = [case.staff_id]
    if kind == "RISK_ESCALATED":
        recipients = db.scalars(select(Staff.staff_id).where(Staff.role == "DEAN_OFFICE")).all()
    for recipient in recipients:
        db.add(Notice(staff_id=recipient, type=kind, title=TITLES[kind],
                      body=f"Случай №{case.risk_case_id}", link=f"/risk-cases/{case.risk_case_id}"))


def apply_predictions(db: Session, ids: Sequence[int]) -> None:
    """Обрабатываем весь пакет. Старые прогнозы этапа 4 без случаев не мешают первому открытию."""
    # Сначала блокируем карточки, чтобы учесть закрытие параллельным PATCH.
    stmt = select(Case).from_statement(text("""
        SELECT c.* FROM analytics.risk_case c
        JOIN analytics.prediction p USING (student_id, subject_id)
        WHERE p.prediction_id = ANY(:ids) AND c.status = ANY(:statuses)
        ORDER BY c.risk_case_id FOR UPDATE OF c
    """)).execution_options(populate_existing=True)
    opened = {(c.student_id, c.subject_id): c for c in
              db.scalars(stmt, {"ids": list(ids), "statuses": list(OPEN)})}
    current = db.execute(text("""
        SELECT p.prediction_id, p.student_id, p.subject_id, p.risk_level, teacher.staff_id,
               EXISTS (
                   SELECT 1 FROM analytics.risk_case c
                   WHERE (c.student_id, c.subject_id) = (p.student_id, p.subject_id)
                     AND c.status IN ('RESOLVED', 'FALSE_POSITIVE')
                     AND NOT EXISTS (
                         SELECT 1 FROM analytics.prediction low
                         WHERE (low.student_id, low.subject_id) = (p.student_id, p.subject_id)
                           AND low.prediction_id BETWEEN c.prediction_id AND p.prediction_id
                           AND low.risk_level <> 'HIGH'
                     )
               ) AS already_closed
        FROM analytics.prediction p
        JOIN academic.student s USING (student_id)
        LEFT JOIN LATERAL (
            SELECT min(ss.staff_id) AS staff_id
            FROM academic.staff_subject ss JOIN academic.staff t USING (staff_id)
            WHERE ss.group_id = s.group_id AND ss.subject_id = p.subject_id AND t.role = 'TEACHER'
        ) teacher ON true
        WHERE p.prediction_id = ANY(:ids)
    """), {"ids": list(ids)}).all()
    created = []
    for row in current:
        case = opened.get((row.student_id, row.subject_id))
        if row.risk_level != "HIGH":
            if case and case.status == "IN_PROGRESS":
                transition(case, "RESOLVED")
        elif case:
            case.prediction_id = row.prediction_id
        elif not row.already_closed and row.staff_id is not None:
            created.append(Case(student_id=row.student_id, subject_id=row.subject_id,
                                prediction_id=row.prediction_id, staff_id=row.staff_id))
    db.add_all(created)
    db.flush()
    for case in created:
        notify(db, case, "RISK_DETECTED")


def remind_overdue(db: Session) -> None:
    now = datetime.now(UTC)
    deadline = now - timedelta(days=14)
    stmt = select(Case).where(Case.status == "IN_PROGRESS", Case.reminded_at.is_(None),
                              Case.in_progress_at <= deadline).with_for_update(skip_locked=True)
    for case in db.scalars(stmt):
        notify(db, case, "RISK_CASE_OVERDUE")
        case.reminded_at = now
