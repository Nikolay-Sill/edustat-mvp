"""Недельные показатели для дашборда и Excel. Временная зона среза — UTC."""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.academic.models import Student
from app.analytics.schemas import WeeklyMetric
from app.integration.models import Activity, ExamResult


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def weekly_metrics(db: Session, groups: list[int], pairs: list[tuple[int, int]] | None,
                   subjects: list[int], start: date, end: date) -> dict[int, list[WeeklyMetric]]:
    # Агрегируем оценки и активность раздельно, иначе JOIN размножит строки обеих таблиц.
    group = Student.group_id
    sizes = dict(db.execute(select(group, func.count()).where(group.in_(groups)).group_by(group)).all())
    since = datetime.combine(start, time.min, UTC)
    until = datetime.combine(end, time.max, UTC)

    def series(model, timestamp, value):
        week = func.date_trunc("week", func.timezone("UTC", timestamp)).label("week")
        stmt = (select(group, week, value.label("value"))
                .join_from(model, Student, Student.student_id == model.student_id)
                .where(group.in_(groups), timestamp.between(since, until)).group_by(group, week))
        if pairs is not None:
            stmt = stmt.where(tuple_(group, model.subject_id).in_(pairs))
        if subjects:
            stmt = stmt.where(model.subject_id.in_(subjects))
        return stmt

    exam = ExamResult
    by_pair = series(exam, exam.exam_date, func.avg(exam.score / exam.max_score * 100)).group_by(
        exam.student_id, exam.subject_id).subquery().c
    avg = select(by_pair.group_id, by_pair.week, func.round(func.avg(by_pair.value), 1)).group_by(
        by_pair.group_id, by_pair.week)
    actions = series(Activity, Activity.occurred_at, func.sum(Activity.action_count))
    scores = {(g, w.date()): v for g, w, v in db.execute(avg)}
    totals = {(g, w.date()): v for g, w, v in db.execute(actions)}
    result = {}
    for g in groups:
        rows = []
        week = monday(start)
        while start <= end and week <= end:
            rows.append(WeeklyMetric(week_start=week, avg_score_pct=scores.get((g, week)),
                                     avg_actions_per_student=round(totals.get((g, week), 0)
                                                                   / max(1, sizes.get(g, 0)), 2)))
            week += timedelta(weeks=1)
        result[g] = rows
    return result
