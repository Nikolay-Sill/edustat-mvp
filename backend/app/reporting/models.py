"""Хранилище заданий V2 и контракт FR-21."""

from datetime import date, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

ReportType = Literal["RISK_SUMMARY", "GROUP_PERFORMANCE"]


class Job(Base):
    __tablename__ = "report"
    __table_args__ = {"schema": "reporting"}

    report_id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    staff_id: Mapped[int]
    report_type: Mapped[str]
    format: Mapped[str] = mapped_column(default="XLSX")
    filters: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(default="QUEUED")
    file_path: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ready_at: Mapped[datetime | None]
    expires_at: Mapped[datetime] = mapped_column(server_default=text("now() + interval '7 days'"))


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_ids: list[int] = Field(default_factory=list)
    subject_ids: list[int] = Field(default_factory=list)
    date_from: date | None = None
    date_to: date | None = None

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("Начало периода позже окончания")
        return self


class ReportRequest(BaseModel):
    report_type: ReportType
    format: Literal["XLSX"]
    filters: Filters = Field(default_factory=Filters)


class Report(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    report_id: UUID
    report_type: ReportType
    format: Literal["XLSX"]
    status: Literal["QUEUED", "IN_PROGRESS", "READY", "FAILED"]
    created_at: datetime
    ready_at: datetime | None
