"""FR-06, FR-18, FR-21. Успеваемость с учётом периода и доступных пар группы и дисциплины."""

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time
from statistics import mean

from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.academic.models import StaffSubject, Student, Subject
from app.analytics.models import Prediction
from app.analytics.weekly import weekly_metrics
from app.integration.models import Activity, Assessment, ExamResult
from app.reporting.sheets import append, sheet

LEVELS = ("LOW", "MEDIUM", "HIGH")
EXAM_TYPES = {"TEST": "Тест", "CONTROL_WORK": "Контрольная работа",
              "MIDTERM": "Промежуточный контроль", "EXAM": "Экзамен"}


def enrollment(groups, pairs, subjects):
    # DISTINCT исключает дубли при нескольких преподавателях одной дисциплины.
    link = StaffSubject
    stmt = select(link.group_id, link.subject_id).where(link.group_id.in_(list(groups)))
    if pairs is not None:
        stmt = stmt.where(tuple_(link.group_id, link.subject_id).in_(pairs))
    if subjects:
        stmt = stmt.where(link.subject_id.in_(subjects))
    assigned = stmt.distinct().subquery()
    links = assigned.c
    return (select(Student.student_id, Student.full_name, Student.group_id,
                   links.subject_id, Subject.subject_name)
            .join_from(Student, assigned, Student.group_id == links.group_id)
            .join(Subject, Subject.subject_id == links.subject_id).subquery())


def scoped(roster, model, *columns):
    return (select(roster.c.student_id, roster.c.subject_id, *columns)
            .join_from(roster, model, (model.student_id == roster.c.student_id)
                       & (model.subject_id == roster.c.subject_id)))


def latest_levels(db, roster):
    # created_at — время запуска модели, не виртуальная дата LMS.
    p = Prediction
    rank = func.row_number().over(partition_by=(p.student_id, p.subject_id),
                                  order_by=(p.created_at.desc(), p.prediction_id.desc()))
    rows = scoped(roster, p, p.risk_level, rank.label("rank")).subquery().c
    latest = db.execute(select(rows).where(rows.rank == 1))
    return {(r.student_id, r.subject_id): r.risk_level for r in latest}


def charts(page, group, first, last, anchor):
    weeks = Reference(page, min_col=2, min_row=first, max_row=last)
    for col, chart, title, pos in [(3, LineChart(), "Средний балл, %", "F"),
                                    (4, BarChart(), "Действий на студента", "P")]:
        chart.title = f"{group} · {title}"
        chart.legend = None
        chart.height, chart.width = 7.5, 15
        chart.y_axis.scaling.min = 0
        chart.add_data(Reference(page, min_col=col, min_row=first, max_row=last))
        chart.set_categories(weeks)
        chart.x_axis.numFmt = "dd.mm"
        if col == 3:
            chart.y_axis.scaling.max = 100
            chart.series[0].graphicalProperties.line.solidFill = "08786B"
            chart.series[0].marker.symbol = "circle"
        else:
            chart.type = "col"
            chart.series[0].graphicalProperties.solidFill = "547ACB"
        page.add_chart(chart, f"{pos}{anchor}")


def dynamics(book, db, groups, pairs, subjects, start, end):
    page = sheet(book, "Динамика", ["Группа", "Неделя с", "Средний балл, %", "Действий на студента"],
                 [22, 18, 24, 28])
    data = weekly_metrics(db, list(groups), pairs, subjects, start, end)
    row = 2
    for i, (group, metrics) in enumerate(data.items()):
        first = row
        for m in metrics:
            append(page, [groups[group], m.week_start, m.avg_score_pct, m.avg_actions_per_student])
            row += 1
        if row > first:
            charts(page, groups[group], first, row - 1, 2 + i * 17)
    page.auto_filter.ref = page.dimensions


def performance_report(db: Session, groups, pairs, subjects, start: date, end: date, book, summary):
    students = sheet(book, "Успеваемость студентов",
                     ["Группа", "ФИО", "Дисциплина", "Балл, %", "Сдано, %", "Пропущено",
                      "Действий за 7 дней", "Последний риск"], [20, 42, 44, 16, 16, 18, 24, 22])
    dynamics(book, db, groups, pairs, subjects, start, end)
    results = sheet(book, "Результаты контроля",
                    ["Группа", "ФИО", "Дисциплина", "Дата (UTC)", "Мероприятие", "Балл", "Максимум",
                     "Результат, %"], [20, 42, 44, 18, 32, 14, 16, 18])
    roster = enrollment(groups, pairs, subjects)
    c = roster.c
    since = datetime.combine(start, time.min, UTC)
    until = datetime.combine(end, time.max, UTC)
    week = datetime.combine(date.fromordinal(max(1, end.toordinal() - 6)), time.min, UTC)
    activity = (scoped(roster, Activity, func.sum(Activity.action_count))
                .where(Activity.occurred_at.between(week, until)).group_by(c.student_id, c.subject_id))
    actions = {(s, d): n for s, d, n in db.execute(activity)}
    levels = latest_levels(db, roster)
    due = defaultdict(set)
    plan = select(Assessment.subject_id, Assessment.assessment_id).where(
        Assessment.subject_id.in_(select(c.subject_id)), Assessment.due_at.between(since, until))
    for subject, assignment in db.execute(plan):
        due[subject].add(assignment)

    # Досрочная сдача до начала периода засчитывается, если срок задания попал в период.
    exam = ExamResult
    submitted = defaultdict(set)
    scores = defaultdict(list)
    exams = (scoped(roster, exam, c.group_id, c.full_name, c.subject_name, exam.exam_date, exam.score,
                    exam.max_score, exam.assessment_id, exam.exam_type)
             .where(exam.exam_date <= until)
             .order_by(c.group_id, c.full_name, c.subject_name, exam.exam_date, exam.exam_result_id))
    for r in db.execute(exams):
        key = r.student_id, r.subject_id
        if r.assessment_id in due[r.subject_id]:
            submitted[key].add(r.assessment_id)
        if r.exam_date < since:
            continue
        pct = float(r.score / r.max_score * 100)
        scores[key].append(pct)
        append(results, [groups[r.group_id], r.full_name, r.subject_name, r.exam_date.astimezone(UTC).date(),
                         EXAM_TYPES.get(r.exam_type, r.exam_type), r.score, r.max_score, round(pct, 1)])

    counts = dict(db.execute(select(Student.group_id, func.count()).where(Student.group_id.in_(list(groups)))
                             .group_by(Student.group_id)).all())
    worst = defaultdict(dict)
    group_scores, shares, totals = defaultdict(list), defaultdict(list), Counter()
    for r in db.execute(select(roster).order_by(c.group_id, c.full_name, c.student_id, c.subject_name)):
        key, group = (r.student_id, r.subject_id), r.group_id
        score = share = missed = None
        if scores[key]:
            average = mean(scores[key])
            group_scores[group].append(average)
            score = round(average, 1)
        if due[r.subject_id]:
            done, planned = len(submitted[key]), len(due[r.subject_id])
            missed = planned - done
            shares[group].append(100 * done / planned)
            share = round(100 * done / planned, 1)
        level = levels.get(key)
        if level:
            worst[group][r.student_id] = max(worst[group].get(r.student_id, 0), LEVELS.index(level))
        totals[group] += actions.get(key, 0)
        append(students, [groups[group], r.full_name, r.subject_name, score, share, missed,
                          actions.get(key, 0), level or "Нет прогноза"])
    for page in [students, results]:
        page.auto_filter.ref = page.dimensions

    summary.column_dimensions["B"].width = 38
    summary.append(["Период", "Оценки и сроки заданий за период. Пустая ячейка — нет данных."])
    summary.append(["Активность", "Число действий за семь дней до конца среза включительно."])
    summary.append(["Риск", "Последний прогноз по паре. Для студента — максимум по дисциплинам."])
    for row in range(3, summary.max_row + 1):
        summary.merge_cells(start_row=row, start_column=2, end_row=row, end_column=9)
        summary.cell(row, 2).alignment = Alignment(wrap_text=True, vertical="center")
        summary.row_dimensions[row].height = 30
    summary.append(["Группа", "Студентов", "Балл, %", "Сдано, %", "Действий на студента за 7 дней",
                    *LEVELS, "Без прогноза"])
    header = summary.max_row
    for cell in summary[header]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="185C59")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        if cell.column > 2:
            summary.column_dimensions[cell.column_letter].width = 18
    summary.row_dimensions[header].height = 38
    for group, name in groups.items():
        distribution = Counter(worst[group].values())
        size = counts.get(group, 0)
        append(summary, [name, size, round(mean(group_scores[group]), 1) if group_scores[group] else None,
                         round(mean(shares[group]), 1) if shares[group] else None,
                         round(totals[group] / size, 2) if size else None,
                         distribution[0], distribution[1], distribution[2], size - len(worst[group])])
    summary.auto_filter.ref = f"A{header}:I{summary.max_row}"
    summary.freeze_panes = f"B{header + 1}"
