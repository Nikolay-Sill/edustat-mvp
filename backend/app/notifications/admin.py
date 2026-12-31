"""FR-04, FR-07. Технические уведомления без персональных данных студентов и трассировок."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.academic.models import Staff
from app.auth.access import AppUser
from app.notifications.models import Notice


def notify_admins(db: Session, kind: str, title: str, body: str, link: str,
                  recipient: int | None = None) -> None:
    users = select(Staff.staff_id).join(AppUser).where(Staff.role == "ADMIN", AppUser.is_active)
    if recipient is not None:
        users = users.where(Staff.staff_id == recipient)
    for staff_id in db.scalars(users):
        db.add(Notice(staff_id=staff_id, type=kind, title=title, body=body, link=link))


def sync_failed(db: Session, job, reason: str) -> None:
    notify_admins(db, "SYNC_FAILED", "Ошибка синхронизации с LMS",
                  f"Задание №{job.sync_job_id} · {job.lms_source.upper()}. {reason}", "/admin/history")
