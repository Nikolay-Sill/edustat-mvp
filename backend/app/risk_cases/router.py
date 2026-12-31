from datetime import datetime
from math import ceil
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select, tuple_

from app.academic.models import Student, StudyGroup, Subject
from app.auth.access import AcademicStaff, DbSession, assignments, check_access
from app.core.errors import ProblemException
from app.core.pagination import Page, PageParams, page_params
from app.core.schemas import PROBLEM_RESPONSES
from app.risk_cases.models import Case, dean_visible
from app.risk_cases.service import notify
from app.risk_cases.transitions import ALLOWED_TRANSITIONS, RiskCaseStatus, transition

router = APIRouter(tags=["RiskCases"])


class RiskCase(BaseModel):
    risk_case_id: int
    prediction_id: int
    student_id: int
    full_name: str
    group_name: str
    subject_name: str
    subject_id: int
    staff_id: int
    status: RiskCaseStatus
    measure: str | None
    comment: str | None
    dean_decision: str | None
    created_at: datetime
    closed_at: datetime | None
    allowed_transitions: list[RiskCaseStatus] = Field(default_factory=list)


def case_query():
    return (select(Case.__table__, Student.full_name, StudyGroup.group_name, Subject.subject_name)
            .join(Student, Student.student_id == Case.student_id)
            .join(StudyGroup, StudyGroup.group_id == Student.group_id)
            .join(Subject, Subject.subject_id == Case.subject_id))


def visible_cases(staff):
    stmt = case_query()
    if staff.role == "TEACHER":
        stmt = stmt.where(
            Case.staff_id == staff.staff_id,
            tuple_(Student.group_id, Case.subject_id).in_(assignments(staff)))
    elif staff.role == "DEAN_OFFICE":
        stmt = stmt.where(dean_visible())
    else:
        raise ProblemException(403, "Нет доступа к случаям риска")
    return stmt


def card(row, role: str) -> RiskCase:
    result = RiskCase.model_validate(row)
    if (result.status == "ESCALATED") == (role == "DEAN_OFFICE"):
        result.allowed_transitions = sorted(ALLOWED_TRANSITIONS[result.status])
    return result


class RiskCaseUpdate(BaseModel):
    status: RiskCaseStatus
    measure: str | None = Field(None, max_length=255)
    comment: str | None = Field(None, max_length=2000)


@router.get("/risk-cases", operation_id="listRiskCases", summary="Случаи риска",
            responses=PROBLEM_RESPONSES(400, 401, 403))
def list_cases(db: DbSession, staff: AcademicStaff, paging: Annotated[PageParams, Depends(page_params)],
               status: RiskCaseStatus | None = None) -> Page[RiskCase]:
    stmt = visible_cases(staff)
    if status:
        stmt = stmt.where(Case.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(Case.risk_case_id.desc()).offset(paging.offset).limit(paging.size))
    return Page[RiskCase](items=[card(row, staff.role) for row in rows.mappings()], page=paging.page,
                          size=paging.size, total_elements=total, total_pages=ceil(total / paging.size))


@router.get("/risk-cases/{risk_case_id}", operation_id="getRiskCase", summary="Карточка случая",
            responses=PROBLEM_RESPONSES(401, 403, 404))
def get_case(risk_case_id: int, db: DbSession, staff: AcademicStaff) -> RiskCase:
    stmt = visible_cases(staff).where(Case.risk_case_id == risk_case_id)
    row = db.execute(stmt).mappings().one_or_none()
    if row is None:
        if db.get(Case, risk_case_id) is None:
            raise ProblemException(404, "Случай риска не найден")
        raise ProblemException(403, "Нет доступа к случаю риска")
    return card(row, staff.role)


@router.patch("/risk-cases/{risk_case_id}", operation_id="updateRiskCase", summary="Обновить статус случая",
              responses=PROBLEM_RESPONSES(400, 401, 403, 404, 409))
def update_case(risk_case_id: int, data: RiskCaseUpdate, db: DbSession, staff: AcademicStaff) -> RiskCase:
    case = db.get(Case, risk_case_id, with_for_update=True, populate_existing=True)
    if case is None:
        raise ProblemException(404, "Случай риска не найден")
    if staff.role == "TEACHER" and staff.staff_id == case.staff_id:
        check_access(db, staff, db.get(Student, case.student_id).group_id, case.subject_id)
        if case.status == "ESCALATED":
            raise ProblemException(403, "Переданный случай закрывает деканат")
    elif staff.role != "DEAN_OFFICE" or case.status != "ESCALATED":
        raise ProblemException(403, "Нет доступа к случаю риска")

    transition(case, data.status, comment=data.comment, measure=data.measure)
    if case.status == "ESCALATED":
        notify(db, case, "RISK_ESCALATED")
    db.commit()
    row = db.execute(case_query().where(Case.risk_case_id == risk_case_id)).mappings().one()
    return card(row, staff.role)
