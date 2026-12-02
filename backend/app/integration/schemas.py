"""Схемы запросов и ответов: повторяют SyncJob и тело POST /sync-jobs из edustat-openapi.yaml."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SyncStatus = Literal["RUNNING", "SUCCESS", "FAILED"]


class SyncJob(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sync_job_id: int
    lms_source: str
    status: SyncStatus
    # records_loaded в спецификации не nullable: пока задание выполняется, поле не отдаётся
    # (response_model_exclude_none в роутере); error_message и finished_at — тоже только когда есть
    records_loaded: int | None = None
    error_message: str | None = None
    started_at: datetime
    finished_at: datetime | None = None


class SyncJobCreate(BaseModel):
    lms_source: str = Field(examples=["oulad"])
    updated_from: datetime | None = Field(
        None, description="Загрузить записи начиная с этого момента. Если не задано — с даты "
                          "последней загруженной записи (инкрементальная загрузка, FR-01)")

    @field_validator("updated_from")
    @classmethod
    def _assume_utc(cls, value: datetime | None) -> datetime | None:
        # Спецификация: даты в ISO 8601 (UTC). Время без зоны считаем UTC, а не локальным
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value
