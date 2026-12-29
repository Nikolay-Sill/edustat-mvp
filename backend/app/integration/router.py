"""Управление синхронизацией с LMS: POST /sync-jobs (FR-02), GET /sync-jobs (журнал)."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.access import require_admin
from app.core.config import get_settings
from app.core.db import SessionFactory, get_db, get_session_factory
from app.core.errors import ProblemException
from app.core.pagination import Page, PageParams, page_params, paginate
from app.core.schemas import PROBLEM_RESPONSES, Problem
from app.integration import models, schemas, service
from app.integration.connectors.base import LmsConnector
from app.integration.connectors.oulad import OuladConnector

router = APIRouter(tags=["Integration"], dependencies=[Depends(require_admin)])

DbSession = Annotated[Session, Depends(get_db)]
Paging = Annotated[PageParams, Depends(page_params)]


def get_connector() -> LmsConnector:
    """Коннектор к LMS. В MVP один — мок на OULAD; в тестах подменяется на набор-фикстуру."""
    settings = get_settings()
    return OuladConnector(settings.oulad_interim_dir, settings.oulad_presentations,
                          settings.presentation_start)


def get_simulation_date() -> date:
    """«Сегодня» для исторических данных (docs/deviations.md, п. 2)."""
    return get_settings().simulation_date


@router.get("/sync-jobs", response_model=Page[schemas.SyncJob], response_model_exclude_none=True,
            operation_id="listSyncJobs", summary="Журнал синхронизаций с LMS (ADMIN)",
            responses=PROBLEM_RESPONSES(400, 401, 403))
def list_sync_jobs(db: DbSession, paging: Paging,
                   status: Annotated[schemas.SyncStatus | None, Query()] = None) -> Page[schemas.SyncJob]:
    job = models.SyncJob
    stmt = select(job).order_by(job.started_at.desc(), job.sync_job_id.desc())
    if status is not None:
        stmt = stmt.where(job.status == status)
    return paginate(db, stmt, paging, schemas.SyncJob.model_validate)


@router.post("/sync-jobs", status_code=202, response_model=schemas.SyncJob,
             response_model_exclude_none=True, operation_id="startSyncJob",
             summary="Запустить внеплановую синхронизацию (ADMIN)",
             responses={**PROBLEM_RESPONSES(400, 401, 403),
                        409: {"model": Problem, "description": "Синхронизация по этому источнику уже "
                              "выполняется", "content": {"application/problem+json": {}}}})
def start_sync_job(body: schemas.SyncJobCreate, db: DbSession, background: BackgroundTasks,
                   session_factory: Annotated[SessionFactory, Depends(get_session_factory)],
                   connector: Annotated[LmsConnector, Depends(get_connector)],
                   simulation_date: Annotated[date, Depends(get_simulation_date)]) -> schemas.SyncJob:
    source = get_settings().lms_source
    if body.lms_source != source:
        raise ProblemException(400, f"Неизвестный источник «{body.lms_source}». Доступен: {source}",
                               "Validation error")
    job = service.start_job(db, body.lms_source)
    # Ответ 202 уходит сразу, загрузка идёт после него в фоне со своей сессией БД
    background.add_task(service.run_job, session_factory, job.sync_job_id, connector,
                        body.updated_from, service.end_of_simulation_day(simulation_date))
    return schemas.SyncJob.model_validate(job)
