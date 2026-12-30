"""Выгрузки XLSX. Запросы ограничены сохранёнными группами и парами дисциплин."""

from collections import Counter
from datetime import UTC, date, datetime, time
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.academic.models import Student, StudyGroup, Subject
from app.analytics.models import Prediction
from app.analytics.risk_groups import load_factors
from app.analytics.schemas import RiskFactor
from app.analytics.weekly import monday, weekly_metrics
from app.core.config import get_settings
from app.reporting.models import Filters, Job
from app.risk_cases.models import Case

FACTORS = {
    "avg_score_pct": "Средний балл", "submitted_share": "Доля сданных заданий",
    "missed_assignments": "Пропущено заданий", "actions_7d": "Действий за 7 дней",
    "actions_14d": "Действий за 14 дней", "active_days_14d": "Активных дней за 14 дней",
    "activity_drop_14d": "Изменение активности за 14 дней", "actions_total": "Всего действий",
    "days_since_last_activity": "Дней без активности", "test_actions_total": "Действий в тестах",
    "forum_actions_total": "Действий на форумах",
}


def format_factor(f: RiskFactor) -> str:
    value = f.value * 100 if f.unit == "ratio" else f.value
    unit = {"ratio": " %", "percent": " %", "hours": " ч"}.get(f.unit, "")
    return f"{FACTORS.get(f.factor, f.factor)}: {value:g}{unit}"


def sheet(book, title, headers, widths):
    page = book.create_sheet(title)
    page.freeze_panes = "A2"
    page.append(headers)
    page.row_dimensions[1].height = 25
    for i, width in enumerate(widths, 1):
        page.column_dimensions[get_column_letter(i)].width = width
        cell = page.cell(1, i)
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="185C59")
        cell.alignment = Alignment(vertical="center", horizontal="center")
    return page


def append(page, values):
    # Значения из справочника могут начинаться со знака равенства.
    cells = [Cell(page, value=value) for value in values]
    for cell in cells:
        if cell.data_type == "f":
            cell.data_type = "s"
    page.append(cells)


def risk_summary(db, job, filters, groups, pairs, book, summary):
    p = Prediction
    stmt = (select(p, Student.full_name, Student.group_id)
            .join(Student, Student.student_id == p.student_id)
            .where(Student.group_id.in_(list(groups))))
    if pairs is not None:
        stmt = stmt.where(tuple_(Student.group_id, p.subject_id).in_(pairs))
    if filters.subject_ids:
        stmt = stmt.where(p.subject_id.in_(filters.subject_ids))
    if filters.date_from:
        stmt = stmt.where(p.created_at >= datetime.combine(filters.date_from, time.min, UTC))
    if filters.date_to:
        stmt = stmt.where(p.created_at <= datetime.combine(filters.date_to, time.max, UTC))
    position = func.row_number().over(partition_by=(p.student_id, p.subject_id),
                                      order_by=(p.created_at.desc(), p.prediction_id.desc()))
    ranked = stmt.add_columns(position.label("position")).subquery()
    latest = ranked.c
    visible = Case.staff_id == job.staff_id if pairs is not None else Case.status == "ESCALATED"
    query = (select(latest).where(latest.position == 1)
             .order_by(latest.group_id, latest.risk_probability.desc(), latest.student_id))
    subjects = dict(db.execute(select(Subject.subject_id, Subject.subject_name)).all())
    page = sheet(book, "Студенты", ["ФИО", "Группа", "Дисциплина", "Риск, %", "Уровень",
                                   "Факторы", "Дата прогноза (UTC)", "Статус случая"],
                 [40, 20, 42, 14, 15, 98, 25, 22])
    highest = {}
    levels = ["LOW", "MEDIUM", "HIGH"]
    for rows in db.execute(query).partitions(1000):
        ids = [row.prediction_id for row in rows]
        factors = load_factors(db, ids)
        cases = dict(db.execute(select(Case.prediction_id, Case.status)
                                .where(Case.prediction_id.in_(ids), visible)).all())
        for r in rows:
            highest[r.student_id] = max(highest.get(r.student_id, 0), levels.index(r.risk_level))
            detail = "; ".join(map(format_factor, factors.get(r.prediction_id, [])))
            append(page, [r.full_name, groups[r.group_id], subjects[r.subject_id],
                          float(r.risk_probability * 100),
                          r.risk_level, detail, r.created_at.astimezone(UTC).replace(tzinfo=None),
                          cases.get(r.prediction_id)])
    page.auto_filter.ref = page.dimensions
    summary.append(["Студентов с прогнозом", len(highest)])
    counts = Counter(highest.values())
    for i, level in enumerate(levels):
        summary.append([level, counts[i]])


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
    summary.append(["Отчёт", "Группа риска" if risk else "Успеваемость группы"])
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
        page = sheet(book, "Успеваемость", ["Группа", "Неделя с", "Средний балл, %", "Действий на студента"],
                     [25, 20, 25, 28])
        data = weekly_metrics(db, list(groups), pairs, filters.subject_ids, start, end)
        for group, metrics in data.items():
            for m in metrics:
                append(page, [groups[group], m.week_start, m.avg_score_pct, m.avg_actions_per_student])
        page.auto_filter.ref = page.dimensions
    book.save(path)
