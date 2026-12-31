"""FR-21. Срез прогнозов и работа по доступным случаям риска."""

from collections import Counter, defaultdict
from datetime import UTC, datetime, time

from openpyxl.chart import BarChart, PieChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.series import DataPoint
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func, or_, select, tuple_

from app.academic.models import StaffSubject, Student, Subject
from app.analytics.models import Prediction
from app.analytics.risk_groups import load_factors
from app.analytics.schemas import RiskFactor
from app.reporting.sheets import append, sheet
from app.risk_cases.models import Case, dean_visible
from app.risk_cases.transitions import OPEN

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


LEVELS = ("LOW", "MEDIUM", "HIGH")
LABELS = ("Низкий", "Средний", "Высокий")
COLORS = ("08786B", "D18A12", "BD354D")
STATUS = {"NEW": "Новый", "IN_PROGRESS": "В работе", "ESCALATED": "Передан в деканат",
          "RESOLVED": "Решён", "FALSE_POSITIVE": "Ложное срабатывание"}


def scope(stmt, model, groups, pairs, subjects):
    stmt = stmt.join(Student, Student.student_id == model.student_id).where(
        Student.group_id.in_(list(groups)))
    if pairs is not None:
        stmt = stmt.where(tuple_(Student.group_id, model.subject_id).in_(pairs))
    if subjects:
        stmt = stmt.where(model.subject_id.in_(subjects))
    return stmt


def utc(value):
    return value.astimezone(UTC).replace(tzinfo=None) if value else None


def case_rows(db, page, job, groups, pairs, filters, subjects, start, end):
    # Отбор по пересечению интервалов сохраняет случаи, открытые до начала отчётного периода.
    visible = Case.staff_id == job.staff_id if pairs is not None else dean_visible()
    stmt = scope(select(Case, Student.full_name, Student.group_id), Case, groups, pairs, filters.subject_ids)
    if start:
        stmt = stmt.where(or_(Case.closed_at.is_(None), Case.closed_at >= start))
    if end:
        stmt = stmt.where(Case.created_at <= end)
    today = datetime.now(UTC).date()
    counts = Counter()
    by_prediction = {}
    rows = db.execute(stmt.where(visible).order_by(Case.risk_case_id.desc()))
    for index, (case, name, group) in enumerate(rows, start=2):
        opened, closed = utc(case.created_at), utc(case.closed_at)
        days = ((closed.date() if closed else today) - opened.date()).days
        counts[case.status] += 1
        status = STATUS[case.status]
        by_prediction[case.prediction_id] = (case.risk_case_id, status)
        append(page, [case.risk_case_id, name, groups[group], subjects[case.subject_id], status, opened,
                      case.measure, case.comment, case.dean_decision, closed, days])
        for column in (7, 8, 9):
            page.cell(index, column).alignment = Alignment(wrap_text=True, vertical="top")
    page.auto_filter.ref = page.dimensions
    return counts, by_prediction


def latest_predictions(groups, pairs, filters, start, end):
    p = Prediction
    position = func.row_number().over(partition_by=(p.student_id, p.subject_id),
                                      order_by=(p.created_at.desc(), p.prediction_id.desc()))
    stmt = scope(select(p, Student.full_name, Student.group_id, position.label("position")),
                 p, groups, pairs, filters.subject_ids)
    if start:
        stmt = stmt.where(p.created_at >= start)
    if end:
        stmt = stmt.where(p.created_at <= end)
    latest = stmt.subquery().c
    return (select(latest).where(latest.position == 1)
            .order_by(latest.risk_probability.desc(), latest.group_id, latest.student_id, latest.subject_id))


def student_rows(db, page, query, groups, subjects, cases):
    # У студента может быть несколько дисциплин. Для общего итога берём наивысший уровень.
    highest = defaultdict(dict)
    disciplines = defaultdict(Counter)
    frequent = Counter()
    styles = [PatternFill("solid", fgColor=color) for color in COLORS]
    white = Font(color="FFFFFF", bold=True)
    index = 1
    for rows in db.execute(query).partitions(1000):
        factors = load_factors(db, [row.prediction_id for row in rows])
        for r in rows:
            level = LEVELS.index(r.risk_level)
            students = highest[r.group_id]
            students[r.student_id] = max(students.get(r.student_id, 0), level)
            disciplines[r.subject_id][level] += 1
            top = factors.get(r.prediction_id, [])
            if r.risk_level == "HIGH":
                frequent.update(f.factor for f in top)
            detail = [format_factor(f) for f in top[:3]]
            detail.extend([None] * (3 - len(detail)))
            append(page, [r.full_name, groups[r.group_id], subjects[r.subject_id],
                          float(r.risk_probability * 100), LABELS[level], *detail,
                          utc(r.created_at), *cases.get(r.prediction_id, (None, None))])
            index += 1
            cell = page.cell(index, 5)
            cell.fill, cell.font = styles[level], white
    page.auto_filter.ref = page.dimensions
    return highest, disciplines, frequent


def high_share(counts):
    return counts[2] / counts.total() if counts.total() else None


def distribution_rows(page, items):
    # Пустую долю не подменяем нулём. Группы без прогнозов идут в конце.
    items.sort(key=lambda row: (row[-1] is None, -(row[-1] or 0), row[0]))
    for index, row in enumerate(items, start=2):
        append(page, row)
        page.cell(index, len(row)).number_format = "0.0%"
    page.auto_filter.ref = page.dimensions


def group_chart(page, rows):
    if not rows or rows[0][-1] is None:
        return
    last = 1 + min(10, sum(row[-1] is not None for row in rows))
    chart = BarChart()
    chart.type = "col"
    chart.title = "Доля высокого риска · до 10 групп"
    chart.legend = None
    chart.width = 20
    chart.y_axis.numFmt = "0%"
    chart.y_axis.scaling.min = 0
    chart.add_data(Reference(page, min_col=7, min_row=2, max_row=last))
    chart.set_categories(Reference(page, min_col=1, min_row=2, max_row=last))
    chart.series[0].graphicalProperties.solidFill = COLORS[2]
    page.add_chart(chart, "I2")


def pie_chart(page, first):
    chart = PieChart()
    chart.title = "Риск среди студентов с прогнозом"
    chart.add_data(Reference(page, min_col=2, min_row=first, max_row=first + 2))
    chart.set_categories(Reference(page, min_col=1, min_row=first, max_row=first + 2))
    for i, color in enumerate(COLORS):
        point = DataPoint(idx=i)
        point.graphicalProperties.solidFill = color
        chart.series[0].data_points.append(point)
    chart.dataLabels = DataLabelList()
    chart.dataLabels.showPercent = True
    page.add_chart(chart, "D2")


def overview(page, total, counts, cases, frequent):
    page.column_dimensions["A"].width = 38
    page.column_dimensions["B"].width = 54
    page.append(["Всего студентов", total])
    page.append(["Студентов с прогнозом", counts.total()])
    page.append(["Без прогноза", total - counts.total()])
    first = page.max_row + 1
    for i, label in enumerate(LABELS):
        page.append([label, counts[i]])
        page.cell(first + i, 1).font = Font(bold=True, color=COLORS[i])
    page.append(["Доля высокого риска", high_share(counts)])
    page.cell(page.max_row, 2).number_format = "0.0%"
    if counts.total():
        pie_chart(page, first)
    page.append(["Открытых случаев", sum(cases[k] for k in OPEN)])
    for key in ("NEW", "IN_PROGRESS", "ESCALATED", "RESOLVED", "FALSE_POSITIVE"):
        page.append([STATUS[key], cases[key]])
    page.append(["Частые факторы высокого риска", "Число прогнозов с фактором в первой тройке"])
    for cell in page[page.max_row]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="185C59")
    for factor, count in frequent.most_common(5):
        append(page, [FACTORS.get(factor, factor), count])
    if not frequent:
        page.append(["Нет факторов для подсчёта", None])
    page.append(["Подсчёт студентов", "Максимальный риск по последним прогнозам за период."])
    page.append(["Основание доли", "Среди студентов с прогнозом. Пусто, если прогнозов нет."])
    page.append(["Случаи", "Доступные случаи, открытые хотя бы день в периоде. Статус на дату выгрузки."])
    page.append(["Длительность", "Дни от открытия до закрытия или до выгрузки по UTC."])
    for i in (3, 4, *range(page.max_row - 3, page.max_row + 1)):
        page.cell(i, 2).alignment = Alignment(wrap_text=True, vertical="center")
        page.row_dimensions[i].height = 42


def risk_summary(db, job, filters, groups, pairs, book, summary):
    by_group = sheet(book, "По группам",
                     ["Группа", "Студентов", *LABELS, "Без прогноза", "Доля высокого риска"],
                     [26, 16, 14, 14, 14, 18, 26])
    by_subject = sheet(book, "По дисциплинам",
                       ["Дисциплина", "С прогнозом", *LABELS, "Доля высокого риска"],
                       [46, 18, 14, 14, 14, 26])
    students = sheet(book, "Студенты",
                     ["ФИО", "Группа", "Дисциплина", "Риск, %", "Уровень", "Фактор 1", "Фактор 2",
                      "Фактор 3", "Прогноз (UTC)", "№ случая", "Статус случая"],
                     [42, 22, 42, 14, 16, 45, 45, 45, 25, 16, 26])
    cases = sheet(book, "Случаи риска",
                  ["№ случая", "ФИО", "Группа", "Дисциплина", "Статус", "Открыт (UTC)", "Мера поддержки",
                   "Комментарий", "Решение деканата", "Закрыт (UTC)", "Дней"],
                  [16, 42, 22, 42, 26, 25, 44, 52, 52, 25, 12])
    start = datetime.combine(filters.date_from, time.min, UTC) if filters.date_from else None
    end = datetime.combine(filters.date_to, time.max, UTC) if filters.date_to else None
    subjects = dict(db.execute(select(Subject.subject_id, Subject.subject_name)).all())
    statuses, links = case_rows(db, cases, job, groups, pairs, filters, subjects, start, end)
    query = latest_predictions(groups, pairs, filters, start, end)
    highest, disciplines, frequent = student_rows(db, students, query, groups, subjects, links)
    sizes = dict(db.execute(select(Student.group_id, func.count()).where(Student.group_id.in_(list(groups)))
                            .group_by(Student.group_id)).all())
    overall = Counter()
    rows = []
    for group, name in groups.items():
        counts = Counter(highest[group].values())
        overall.update(counts)
        size = sizes.get(group, 0)
        rows.append([name, size, counts[0], counts[1], counts[2], size - counts.total(), high_share(counts)])
    distribution_rows(by_group, rows)
    group_chart(by_group, rows)

    # Включаем закреплённые дисциплины даже при отсутствии прогнозов.
    if pairs is None:
        assigned = select(StaffSubject.subject_id).where(StaffSubject.group_id.in_(list(groups)))
        ids = set(db.scalars(assigned))
        if filters.subject_ids:
            ids.intersection_update(filters.subject_ids)
    else:
        ids = {s for _, s in pairs}
    rows = []
    for subject in ids.union(disciplines):
        counts = disciplines[subject]
        rows.append([subjects[subject], counts.total(), counts[0], counts[1], counts[2], high_share(counts)])
    distribution_rows(by_subject, rows)
    overview(summary, sum(sizes.values()), overall, statuses, frequent)
