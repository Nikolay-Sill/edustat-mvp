"""Заказ, состояние и скачивание отчётов (FR-21, US-03)."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.responses import FileResponse, RedirectResponse

from app.auth.access import AcademicStaff, DbSession
from app.core.config import get_settings
from app.core.db import SessionFactory, get_session_factory
from app.core.errors import ProblemException
from app.core.schemas import PROBLEM_RESPONSES
from app.reporting import service
from app.reporting.access import check_owner, snapshot
from app.reporting.models import Job, Report, ReportRequest

router = APIRouter(tags=["Reports"])
LOCATION = {"headers": {"Location": {"schema": {"type": "string"}}}}


@router.post("/reports", operation_id="createReport", summary="Сформировать отчёт", status_code=202,
             responses={202: LOCATION, **PROBLEM_RESPONSES(400, 401, 403)})
def create_report(body: ReportRequest, background: BackgroundTasks, db: DbSession, staff: AcademicStaff,
                  factory: Annotated[SessionFactory, Depends(get_session_factory)],
                  response: Response) -> Report:
    start = body.filters.date_from
    if body.report_type == "GROUP_PERFORMANCE" and start and start > get_settings().simulation_date:
        raise ProblemException(400, f"Начало периода позже даты среза {get_settings().simulation_date}")
    job = Job(staff_id=staff.staff_id, report_type=body.report_type,
              filters=snapshot(db, staff, body.filters))
    db.add(job)
    db.commit()
    response.headers["Location"] = f"{get_settings().api_prefix}/reports/{job.report_id}"
    background.add_task(service.generate, factory, job.report_id)
    return Report.model_validate(job)


def owned_job(report_id: UUID, db: DbSession, staff: AcademicStaff) -> Job:
    job = db.get(Job, report_id)
    if job is None:
        raise ProblemException(404, "Отчёт не найден")
    check_owner(db, staff, job)
    return job


OwnedJob = Annotated[Job, Depends(owned_job)]


@router.get("/reports/{report_id}", operation_id="getReport", summary="Статус отчёта",
            responses=PROBLEM_RESPONSES(401, 403, 404))
def get_report(job: OwnedJob) -> Report:
    return Report.model_validate(job)


def ensure_available(job: Job) -> None:
    if job.status != "READY":
        raise ProblemException(409, "Отчёт не готов")
    if service.now() >= job.expires_at or not job.file_path or not service.file_path(job.report_id).is_file():
        raise ProblemException(404, "Файл недоступен. Сформируйте отчёт заново")


@router.get("/reports/{report_id}/file", operation_id="downloadReport", summary="Скачать XLSX",
            status_code=302, response_class=RedirectResponse,
            responses={302: LOCATION, **PROBLEM_RESPONSES(401, 403, 404, 409)})
def download_report(job: OwnedJob, request: Request) -> RedirectResponse:
    ensure_available(job)
    expires = min(job.expires_at, service.now() + timedelta(minutes=15))
    ticket = jwt.encode({"aud": "xlsx", "sub": str(job.report_id), "exp": expires},
                        get_settings().jwt_secret.get_secret_value(), algorithm="HS256")
    target = request.url_for("temporary_file", report_id=job.report_id).include_query_params(ticket=ticket)
    return RedirectResponse(str(target), status_code=302, headers={"Cache-Control": "no-store"})


# Внутренняя цель перенаправления на том же сервере. Помимо ссылки нужен JWT владельца.
@router.get("/files/{report_id}", include_in_schema=False)
def temporary_file(job: OwnedJob, ticket: str) -> FileResponse:
    ensure_available(job)
    try:
        payload = jwt.decode(ticket, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"],
                             audience="xlsx", options={"require": ["exp", "sub"]})
        if payload["sub"] != str(job.report_id) or payload["exp"] <= service.now().timestamp():
            raise jwt.InvalidTokenError()
    except jwt.InvalidTokenError as exc:
        raise ProblemException(403, "Временная ссылка недействительна") from exc
    return FileResponse(service.file_path(job.report_id), filename=f"EduStat-{job.report_id}.xlsx",
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Cache-Control": "private, no-store"})
