"""Точка входа EduStat API (модульный монолит). Запуск: uvicorn app.main:app --reload"""

import asyncio
import logging
from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.academic.router import router as academic_router
from app.analytics.risk_groups import router as risk_groups_router
from app.analytics.router import router as analytics_router
from app.auth.access import ACADEMIC_ROLES, STAFF_ROLES
from app.auth.router import router as auth_router
from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.errors import register_error_handlers
from app.integration.router import router as integration_router
from app.notifications.router import router as notifications_router
from app.reporting.router import router as reporting_router
from app.reporting.service import cleanup
from app.risk_cases.router import router as cases_router
from app.risk_cases.service import remind_overdue


def clean_reports(startup: bool = False) -> None:
    with get_sessionmaker().begin() as db:
        cleanup(db, startup)


def check_reminders() -> None:
    with get_sessionmaker().begin() as db:
        remind_overdue(db)


async def reminders() -> None:
    while True:
        await asyncio.sleep(60)
        try:
            await anyio.to_thread.run_sync(clean_reports)
        except Exception:
            logging.getLogger("edustat").exception("Ошибка очистки отчётов")
        try:
            await anyio.to_thread.run_sync(check_reminders)
        except Exception:
            logging.getLogger("edustat").exception("Ошибка проверки просроченных случаев")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with anyio.create_task_group() as tasks:
        await anyio.to_thread.run_sync(clean_reports, True)
        tasks.start_soon(reminders)
        try:
            yield
        finally:
            tasks.cancel_scope.cancel()


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    app = FastAPI(
        title="EduStat API",
        version="1.0.0",
        description="MVP-прототип. Контракт — docs/specs/edustat-openapi.yaml. "
                    "Ошибки — в формате RFC 7807 (application/problem+json).",
        docs_url="/docs", lifespan=lifespan,
    )
    register_error_handlers(app)
    app.include_router(auth_router, prefix=settings.api_prefix)
    app.include_router(academic_router, prefix=settings.api_prefix)
    app.include_router(integration_router, prefix=settings.api_prefix)
    app.include_router(analytics_router, prefix=settings.api_prefix)
    app.include_router(risk_groups_router, prefix=settings.api_prefix)
    app.include_router(reporting_router, prefix=settings.api_prefix)
    app.include_router(cases_router, prefix=settings.api_prefix)
    app.include_router(notifications_router, prefix=settings.api_prefix)
    app.openapi = lambda: _openapi_without_422(app)
    return app


# Публичный вход не требует роли. Остальные операции перечислены явно.
OPERATION_ROLES = {
    "login": (),
    "getCurrentStaff": STAFF_ROLES,
    "listGroups": STAFF_ROLES,
    "listSubjects": STAFF_ROLES,
    "listStudents": ACADEMIC_ROLES,
    "getStudent": ACADEMIC_ROLES,
    "listStudentPredictions": ACADEMIC_ROLES,
    "getGroupMetrics": ACADEMIC_ROLES,
    "listRiskGroup": ACADEMIC_ROLES,
    "listRiskCases": ACADEMIC_ROLES,
    "createReport": ACADEMIC_ROLES,
    "getReport": ACADEMIC_ROLES,
    "downloadReport": ACADEMIC_ROLES,
    "getRiskCase": ACADEMIC_ROLES,
    "updateRiskCase": ACADEMIC_ROLES,
    "listNotifications": STAFF_ROLES,
    "markNotificationRead": STAFF_ROLES,
    "listSyncJobs": ("ADMIN",),
    "startSyncJob": ("ADMIN",),
    "recalculatePredictions": ("ADMIN",),
}


def _openapi_without_422(app: FastAPI) -> dict:
    """FastAPI сам дописывает в документацию ответ 422, но ошибки валидации мы отдаём как 400
    (responses/BadRequest в спецификации). Убираем 422, чтобы Swagger UI не расходился с контрактом."""
    if app.openapi_schema is None:
        schema = get_openapi(title=app.title, version=app.version, description=app.description,
                             routes=app.routes)
        for path_item in schema["paths"].values():
            for operation in path_item.values():
                roles = OPERATION_ROLES[operation["operationId"]]
                operation["x-roles"] = list(roles)
                if not roles:
                    operation["security"] = []
                access = "Доступно для " + ", ".join(roles) if roles else "Публичный вход"
                operation["description"] = (access + ".\n\n" + operation.get("description", "")).strip()
                operation.get("responses", {}).pop("422", None)
        for name in ("HTTPValidationError", "ValidationError"):
            schema.get("components", {}).get("schemas", {}).pop(name, None)
        app.openapi_schema = schema
    return app.openapi_schema


app = create_app()
