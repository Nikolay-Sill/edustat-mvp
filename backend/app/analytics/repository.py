"""Данные для метрик FR-06 из БД: студенты, их дисциплины и цифровой след → FeatureInputs.

Здесь только чтение и приведение к общему формату; сами метрики считает app/analytics/features.py —
тот же код, что и при обучении модели. Даты в БД хранятся как полночь UTC (docs/deviations.md, п. 3),
поэтому в дату переводятся в UTC.
"""

from collections.abc import Sequence
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.analytics.features import KEY, FeatureInputs


def _frame(session: Session, sql: str, columns: list[str], **params) -> pd.DataFrame:
    stmt = text(sql)
    if "subjects" in params:
        stmt = stmt.bindparams(bindparam("subjects", expanding=True))
    return pd.DataFrame(session.execute(stmt, params).all(), columns=columns)


def load_feature_inputs(session: Session, as_of: date,
                        subject_ids: Sequence[int] | None = None) -> FeatureInputs:
    """Пары «студент — дисциплина» и их цифровой след по состоянию на конец дня as_of.

    Пара — студент группы, за которой закреплена дисциплина (academic.staff_subject): так в EduStat
    определено, что студент изучает дисциплину. Пары без единого действия в LMS тоже попадают
    в выборку — это как раз самые рискованные студенты.
    Записи позже as_of отсекаются уже в SQL (меньше данных в память), а затем ещё раз в
    compute_features — защита от утечки не зависит от того, правильно ли написан запрос.
    """
    until = as_of + timedelta(days=1)
    subject_filter = "" if subject_ids is None else "AND subject_id IN :subjects"
    params = {"until": until} | ({} if subject_ids is None else {"subjects": list(subject_ids)})

    pairs = _frame(session, f"""
        SELECT DISTINCT s.student_id, ss.subject_id
          FROM academic.student s
          JOIN academic.staff_subject ss ON ss.group_id = s.group_id
         WHERE true {subject_filter.replace("subject_id", "ss.subject_id")}
         ORDER BY 1, 2""", KEY, **params)
    pairs["as_of"] = pd.Timestamp(as_of)

    activity = _frame(session, f"""
        SELECT student_id, subject_id, (occurred_at AT TIME ZONE 'UTC')::date, activity_type,
               sum(action_count)
          FROM integration.activity
         WHERE occurred_at < :until {subject_filter}
         GROUP BY 1, 2, 3, 4""", KEY + ["occurred_on", "activity_type", "action_count"], **params)
    # План — целиком, включая будущие сроки: он публикуется в начале курса, и по нему считается
    # досрочная сдача. Доля сданных учитывает только задания со сроком до as_of (в compute_features)
    plan = _frame(session, f"""
        SELECT subject_id, assessment_id, (due_at AT TIME ZONE 'UTC')::date
          FROM integration.assessment
         WHERE true {subject_filter}""", ["subject_id", "assessment_id", "due_on"], **params)
    results = _frame(session, f"""
        SELECT student_id, subject_id, assessment_id, score, max_score, (exam_date AT TIME ZONE 'UTC')::date
          FROM integration.exam_result
         WHERE exam_date < :until {subject_filter}""",
        KEY + ["assessment_id", "score", "max_score", "submitted_on"], **params)
    return FeatureInputs(pairs=pairs, activity=activity, plan=plan, results=results)
