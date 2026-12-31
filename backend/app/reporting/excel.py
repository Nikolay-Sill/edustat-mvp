"""Выгрузки XLSX. Запросы ограничены сохранёнными группами и парами дисциплин."""

from datetime import date
from pathlib import Path

from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.academic.models import StudyGroup, Subject
from app.analytics.weekly import monday
from app.core.config import get_settings
from app.reporting.models import Filters, Job
from app.reporting.performance import performance_report
from app.reporting.risk import risk_summary
from app.reporting.sheets import append, sheet


def write_excel(db: Session, job: Job, path: Path) -> None:
    filters = Filters.model_validate(job.filters["selection"])
    pairs = job.filters["pairs"]
    groups = dict(db.execute(select(StudyGroup.group_id, StudyGroup.group_name)
                             .where(StudyGroup.group_id.in_(job.filters["groups"]))
                             .order_by(StudyGroup.group_name)).all())
    book = Workbook()
    book.remove(book.active)
    summary = sheet(book, "Сводка", ["Параметр", "Значение"], [32, 80])
    risk = job.report_type == "RISK_SUMMARY"
    summary.append(["Отчёт", "Сводка по группе риска" if risk else "Успеваемость группы"])
    append(summary, ["Группы", ", ".join(groups.values())])
    subjects = db.scalars(select(Subject.subject_name).where(Subject.subject_id.in_(filters.subject_ids)))
    append(summary, ["Дисциплины", ", ".join(subjects) or "Все доступные"])
    if risk:
        summary.append(["Начало периода", filters.date_from or "Без ограничения"])
        summary.append(["Конец периода", filters.date_to or "Без ограничения"])
        risk_summary(db, job, filters, groups, pairs, book, summary)
    else:
        cutoff = get_settings().simulation_date
        end = min(cutoff, filters.date_to or cutoff)
        start = filters.date_from or date.fromordinal(max(1, monday(end).toordinal() - 49))
        summary.append(["Начало периода", start])
        summary.append(["Конец периода", end])
        performance_report(db, groups, pairs, filters.subject_ids, start, end, book, summary)
    book.save(path)
