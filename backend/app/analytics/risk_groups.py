"""Список группы риска (FR-12, US-01). Основа — запрос 1 из db/queries."""

from math import ceil
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.academic.models import Student, StudyGroup, Subject
from app.analytics.models import Prediction, PredictionFactor
from app.analytics.schemas import RiskFactor, RiskGroupItem, RiskLevel
from app.auth.access import AcademicStaff, DbSession, assignments, check_access
from app.core.pagination import Page, PageParams, page_params
from app.core.schemas import PROBLEM_RESPONSES
from app.risk_cases.models import Case, dean_visible

router = APIRouter(tags=["Analytics"])


def load_factors(db: Session, ids: list[int]) -> dict[int, list[RiskFactor]]:
    """Один запрос на страницу, порядок факторов соответствует их рангу."""
    result: dict[int, list[RiskFactor]] = {}
    if ids:
        f = PredictionFactor
        stmt = select(f).where(f.prediction_id.in_(ids)).order_by(f.prediction_id, f.rank)
        for row in db.scalars(stmt):
            result.setdefault(row.prediction_id, []).append(
                RiskFactor.model_validate(row, from_attributes=True))
    return result


@router.get("/risk-groups", operation_id="listRiskGroup", summary="Студенты группы риска",
            response_model_exclude_none=True, responses=PROBLEM_RESPONSES(400, 401, 403))
def list_risk_group(db: DbSession, staff: AcademicStaff, paging: Annotated[PageParams, Depends(page_params)],
                    group_id: int | None = None, subject_id: int | None = None,
                    risk_level: RiskLevel | None = None,
                    sort: Literal["risk_probability_desc", "full_name_asc"] = "risk_probability_desc",
                    ) -> Page[RiskGroupItem]:
    p = Prediction
    position = func.row_number().over(
        partition_by=(p.student_id, p.subject_id),
        order_by=(p.created_at.desc(), p.prediction_id.desc())).label("position")
    stmt = select(p, position).join(Student, Student.student_id == p.student_id)
    if staff.role == "TEACHER":
        if group_id is not None or subject_id is not None:
            check_access(db, staff, group_id, subject_id)
        stmt = stmt.where(tuple_(Student.group_id, p.subject_id).in_(assignments(staff)))
    if group_id is not None:
        stmt = stmt.where(Student.group_id == group_id)
    if subject_id is not None:
        stmt = stmt.where(p.subject_id == subject_id)

    # Ранжируем историю до фильтра по уровню, чтобы не вернуть устаревший HIGH.
    ranked = stmt.subquery()
    latest = ranked.c
    # Закрепления уже проверены при отборе прогнозов. Ссылку показываем только для доступных случаев.
    case_scope = Case.staff_id == staff.staff_id if staff.role == "TEACHER" else dean_visible()
    query = (select(latest.prediction_id, latest.student_id, latest.subject_id, latest.risk_probability,
                    latest.risk_level, latest.predicted_grade, latest.created_at.label("calculated_at"),
                    Student.full_name, StudyGroup.group_name, Subject.subject_name, Case.risk_case_id)
             .select_from(ranked).where(latest.position == 1)
             .join(Student, Student.student_id == latest.student_id)
             .join(StudyGroup, StudyGroup.group_id == Student.group_id)
             .join(Subject, Subject.subject_id == latest.subject_id)
             .outerjoin(Case, (Case.prediction_id == latest.prediction_id) & case_scope))
    if risk_level is not None:
        query = query.where(latest.risk_level == risk_level)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    key = Student.full_name if sort == "full_name_asc" else latest.risk_probability.desc()
    ordered = query.order_by(key, latest.student_id, latest.subject_id)
    rows = db.execute(ordered.offset(paging.offset).limit(paging.size)).mappings().all()
    factors = load_factors(db, [row["prediction_id"] for row in rows])
    items = [RiskGroupItem(**row, top_factors=factors.get(row["prediction_id"], [])) for row in rows]
    return Page[RiskGroupItem](items=items, page=paging.page, size=paging.size,
                               total_elements=total, total_pages=ceil(total / paging.size))
