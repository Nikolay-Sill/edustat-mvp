"""Прогнозы и показатели группы: история прогнозов (FR-07 – FR-10), пересчёт, метрики для дашборда.

Пока без авторизации: роли и закрепления преподавателя (FR-24) проверяются с этапа 5,
поэтому ответов 401/403 из спецификации ещё нет (docs/deviations.md, п. 10).
"""

import logging
import uuid
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.academic.models import Student as StudentModel
from app.academic.models import StudyGroup
from app.analytics import prediction, schemas
from app.core.db import SessionFactory, get_db, get_session_factory
from app.core.errors import ProblemException
from app.core.schemas import PROBLEM_RESPONSES
from app.integration.router import get_simulation_date

logger = logging.getLogger("edustat.analytics")

router = APIRouter(tags=["Analytics"])

DbSession = Annotated[Session, Depends(get_db)]
SimulationDate = Annotated[date, Depends(get_simulation_date)]

_LEVELS = ["LOW", "MEDIUM", "HIGH"]


@router.get("/students/{student_id}/predictions", response_model=schemas.PredictionList,
            response_model_exclude_none=True, operation_id="listStudentPredictions",
            summary="История прогнозов студента", responses=PROBLEM_RESPONSES(400, 404))
def list_student_predictions(
        student_id: int, db: DbSession,
        subject_id: Annotated[int | None, Query()] = None,
        only_last: Annotated[bool, Query(description="Вернуть только последний прогноз по каждой "
                                                     "дисциплине")] = True) -> schemas.PredictionList:
    if db.get(StudentModel, student_id) is None:
        raise ProblemException(404, f"Студент с id={student_id} не найден", "Not Found")

    subject_filter = "" if subject_id is None else "AND p.subject_id = :subject_id"
    # Последний прогноз пары — по времени расчёта, при равенстве — по id (расчёт в одной транзакции)
    distinct = "DISTINCT ON (p.subject_id)" if only_last else ""
    order = ("p.subject_id, p.created_at DESC, p.prediction_id DESC" if only_last
             else "p.created_at DESC, p.prediction_id DESC")
    rows = db.execute(text(f"""
        SELECT {distinct} p.prediction_id, p.student_id, p.subject_id, p.risk_probability, p.risk_level,
               p.predicted_grade, mv.algorithm || '-' || mv.version AS model_version, p.created_at
          FROM analytics.prediction p
          JOIN analytics.model_version mv USING (model_version_id)
         WHERE p.student_id = :student_id {subject_filter}
         ORDER BY {order}"""), {"student_id": student_id, "subject_id": subject_id}).mappings().all()

    factors: dict[int, list[schemas.RiskFactor]] = {}
    if rows:
        stmt = text("""SELECT prediction_id, factor, value, unit FROM analytics.prediction_factor
                        WHERE prediction_id IN :ids ORDER BY prediction_id, rank""").bindparams(
            bindparam("ids", expanding=True))
        for pid, factor, value, unit in db.execute(stmt, {"ids": [r["prediction_id"] for r in rows]}):
            factors.setdefault(pid, []).append(schemas.RiskFactor(factor=factor, value=value, unit=unit))

    items = [schemas.Prediction(**row, top_factors=factors.get(row["prediction_id"], [])) for row in rows]
    if only_last:  # DISTINCT ON требует сортировки по дисциплине; в ответе свежие — первыми
        items.sort(key=lambda p: p.created_at, reverse=True)
    return schemas.PredictionList(items=items)


@router.get("/groups/{group_id}/metrics", response_model=schemas.GroupMetrics,
            response_model_exclude_none=True, operation_id="getGroupMetrics",
            summary="Сводные показатели группы для дашборда", responses=PROBLEM_RESPONSES(400, 404))
def get_group_metrics(group_id: int, db: DbSession, as_of: SimulationDate,
                      subject_id: Annotated[int | None, Query()] = None) -> schemas.GroupMetrics:
    """Распределение по уровням считается по студентам: у студента берётся последний прогноз
    по каждой дисциплине, а без фильтра subject_id — самый высокий уровень из них. Так сумма
    распределения не больше students_total (студенты без прогноза в него не входят)."""
    if db.get(StudyGroup, group_id) is None:
        raise ProblemException(404, f"Группа с id={group_id} не найдена", "Not Found")
    params = {"g": group_id, "subject_id": subject_id, "until": as_of + timedelta(days=1)}
    subject_filter = "" if subject_id is None else "AND {col} = :subject_id"

    students_total = db.scalar(text("SELECT count(*) FROM academic.student WHERE group_id = :g"), params)

    # Средний балл (FR-06): как avg_score_pct в app/analytics/features.py — среднее по результатам пары
    # на дату симуляции, затем среднее по парам группы
    avg_score = db.scalar(text(f"""
        SELECT round(avg(pair_avg), 1) FROM (
            SELECT avg(e.score / e.max_score * 100) AS pair_avg
              FROM integration.exam_result e
              JOIN academic.student s USING (student_id)
              JOIN academic.staff_subject ss ON ss.group_id = s.group_id AND ss.subject_id = e.subject_id
             WHERE s.group_id = :g AND e.exam_date < :until {subject_filter.format(col="e.subject_id")}
             GROUP BY e.student_id, e.subject_id) t"""), params)

    by_student = db.execute(text(f"""
        WITH last AS (
            SELECT DISTINCT ON (p.student_id, p.subject_id) p.student_id, p.risk_level, p.created_at
              FROM analytics.prediction p
              JOIN academic.student s USING (student_id)
             WHERE s.group_id = :g {subject_filter.format(col="p.subject_id")}
             ORDER BY p.student_id, p.subject_id, p.created_at DESC, p.prediction_id DESC)
        SELECT student_id,
               max(CASE risk_level WHEN 'HIGH' THEN 2 WHEN 'MEDIUM' THEN 1 ELSE 0 END),
               max(created_at)
          FROM last GROUP BY student_id"""), params).all()

    distribution = dict.fromkeys(_LEVELS, 0)
    for _, level, _ in by_student:
        distribution[_LEVELS[level]] += 1
    return schemas.GroupMetrics(
        group_id=group_id, students_total=students_total,
        avg_score_pct=float(avg_score) if avg_score is not None else None,
        risk_distribution=schemas.RiskDistribution(**distribution),
        calculated_at=max((row[2] for row in by_student), default=None))


@router.post("/predictions/recalculate", status_code=202, response_model=schemas.RecalculateAccepted,
             operation_id="recalculatePredictions", summary="Принудительный пересчёт прогнозов (ADMIN)",
             responses=PROBLEM_RESPONSES(400))
def recalculate_predictions(body: schemas.RecalculateRequest, background: BackgroundTasks,
                            session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
                            as_of: SimulationDate) -> schemas.RecalculateAccepted:
    """Ответ 202 уходит сразу, расчёт идёт в фоне. Метода для статуса задачи в спецификации нет,
    поэтому task_id — ключ для поиска результата в логе (docs/deviations.md, п. 20)."""
    task_id = uuid.uuid4()
    scope = prediction.Scope(group_id=body.group_id, subject_id=body.subject_id)
    logger.info("Пересчёт %s принят: %s, дата %s", task_id, scope.describe(), as_of)
    background.add_task(prediction.run_recalculation, session_factory, task_id, scope, as_of)
    return schemas.RecalculateAccepted(task_id=task_id)
