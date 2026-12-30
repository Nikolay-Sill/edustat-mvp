"""Задания FastAPI и локальное хранилище XLSX для одного процесса MVP."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.academic.models import Staff
from app.core.config import get_settings
from app.core.db import SessionFactory
from app.notifications.models import Notice
from app.reporting.access import check_owner
from app.reporting.excel import write_excel
from app.reporting.models import Job

logger = logging.getLogger("edustat.reporting")


def now() -> datetime:
    return datetime.now(UTC)


def file_path(report_id: UUID) -> Path:
    return get_settings().report_dir / f"{report_id}.xlsx"


def generate(factory: SessionFactory, report_id: UUID) -> None:
    path = file_path(report_id)
    temp = path.with_suffix(".part")
    with factory() as db:
        job = db.get(Job, report_id, with_for_update=True)
        if not job or job.status != "QUEUED":
            return
        job.status = "IN_PROGRESS"
        db.commit()
        try:
            check_owner(db, db.get(Staff, job.staff_id), job)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_excel(db, job, temp)
            temp.replace(path)
            job.status = "READY"
            job.ready_at = now()
            job.expires_at = job.ready_at + timedelta(days=7)
            job.file_path = path.name
            db.add(Notice(staff_id=job.staff_id, type="REPORT_READY", title="Отчёт готов",
                          body="Группа риска" if job.report_type == "RISK_SUMMARY" else "Успеваемость группы",
                          link=f"/reports/{report_id}"))
            db.commit()
        except Exception:
            logger.exception("Ошибка формирования отчёта %s", report_id)
            db.rollback()
            job.status = "FAILED"
            db.commit()
            temp.unlink(missing_ok=True)
            path.unlink(missing_ok=True)


def cleanup(db: Session, startup: bool = False) -> None:
    expired = (Job.expires_at <= now()) & Job.file_path.is_not(None)
    if startup:
        # После перезапуска единственного процесса прежние фоновые задачи уже не выполняются.
        expired |= Job.status.in_(["QUEUED", "IN_PROGRESS"])
    for job in db.scalars(select(Job).where(expired).with_for_update(skip_locked=True)):
        path = file_path(job.report_id)
        try:
            path.unlink(missing_ok=True)
            path.with_suffix(".part").unlink(missing_ok=True)
        except OSError:
            logger.exception("Не удалось удалить файл отчёта %s", job.report_id)
            continue
        job.file_path = None
        if job.status in ("QUEUED", "IN_PROGRESS"):
            job.status = "FAILED"
