from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, tuple_

from app.academic.models import Student
from app.auth.access import AcademicStaff, DbSession, assignments, check_access
from app.core.errors import ProblemException
from app.core.pagination import Page, PageParams, page_params, paginate
from app.core.schemas import PROBLEM_RESPONSES
from app.risk_cases.models import Case
from app.risk_cases.service import notify
from app.risk_cases.transitions import ALLOWED_TRANSITIONS, RiskCaseStatus, transition

router = APIRouter(tags=["RiskCases"])


class RiskCase(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    risk_case_id: int
    prediction_id: int
    student_id: int
    subject_id: int
    staff_id: int
    status: RiskCaseStatus
    measure: str | None
    comment: str | None
    dean_decision: str | None
    created_at: datetime
    closed_at: datetime | None
    allowed_transitions: list[RiskCaseStatus] = Field(default_factory=list)


def card(case: Case, role: str) -> RiskCase:
    result = RiskCase.model_validate(case)
    if (case.status == "ESCALATED") == (role == "DEAN_OFFICE"):
        result.allowed_transitions = sorted(ALLOWED_TRANSITIONS[case.status])
    return result


class RiskCaseUpdate(BaseModel):
    status: RiskCaseStatus
    measure: str | None = Field(None, max_length=255)
    comment: str | None = Field(None, max_length=2000)


@router.get("/risk-cases", operation_id="listRiskCases", summary="Случаи риска",
            responses=PROBLEM_RESPONSES(401, 403))
def list_cases(db: DbSession, staff: AcademicStaff, paging: Annotated[PageParams, Depends(page_params)],
               status: RiskCaseStatus | None = None) -> Page[RiskCase]:
    stmt = select(Case)
    if staff.role == "TEACHER":
        stmt = stmt.join(Student, Student.student_id == Case.student_id).where(
            Case.staff_id == staff.staff_id,
            tuple_(Student.group_id, Case.subject_id).in_(assignments(staff)))
    elif staff.role == "DEAN_OFFICE":
        stmt = stmt.where(Case.status == "ESCALATED")
    else:
        raise ProblemException(403, "Нет доступа к случаям риска")
    if status:
        stmt = stmt.where(Case.status == status)
    return paginate(db, stmt.order_by(Case.risk_case_id.desc()), paging, lambda case: card(case, staff.role))


@router.get("/risk-cases/{risk_case_id}", operation_id="getRiskCase", summary="Карточка случая",
            responses=PROBLEM_RESPONSES(401, 403, 404))
def get_case(risk_case_id: int, db: DbSession, staff: AcademicStaff) -> RiskCase:
    case = db.get(Case, risk_case_id)
    if case is None:
        raise ProblemException(404, "Случай риска не найден")
    if staff.role == "TEACHER" and case.staff_id == staff.staff_id:
        check_access(db, staff, db.get(Student, case.student_id).group_id, case.subject_id)
    elif staff.role != "DEAN_OFFICE" or case.status != "ESCALATED":
        raise ProblemException(403, "Нет доступа к случаю риска")
    return card(case, staff.role)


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
    return card(case, staff.role)
