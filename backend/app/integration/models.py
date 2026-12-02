"""ORM-модели цифрового следа (схема integration, миграции V1, V3, V4). FR-01 – FR-03, FR-06."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# Статусы sync_job (CHECK в V1 и enum SyncJob.status в API)
RUNNING, SUCCESS, FAILED = "RUNNING", "SUCCESS", "FAILED"


class SyncJob(Base):
    __tablename__ = "sync_job"
    __table_args__ = {"schema": "integration"}

    sync_job_id: Mapped[int] = mapped_column(primary_key=True)
    lms_source: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20))
    records_loaded: Mapped[int | None]
    error_message: Mapped[str | None]
    # Значения по умолчанию (now()) ставит БД — server_default, чтобы ORM не подставлял NULL
    started_at: Mapped[datetime] = mapped_column(server_default="now()")
    finished_at: Mapped[datetime | None]


class Activity(Base):
    __tablename__ = "activity"
    __table_args__ = {"schema": "integration"}

    activity_id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("academic.student.student_id"))
    subject_id: Mapped[int] = mapped_column(ForeignKey("academic.subject.subject_id"))
    sync_job_id: Mapped[int] = mapped_column(ForeignKey("integration.sync_job.sync_job_id"))
    lms_record_id: Mapped[str] = mapped_column(String(50))
    activity_type: Mapped[str] = mapped_column(String(30))
    action_count: Mapped[int]
    duration_sec: Mapped[int | None]
    occurred_at: Mapped[datetime]


class ExamResult(Base):
    __tablename__ = "exam_result"
    __table_args__ = {"schema": "integration"}

    exam_result_id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("academic.student.student_id"))
    subject_id: Mapped[int] = mapped_column(ForeignKey("academic.subject.subject_id"))
    sync_job_id: Mapped[int] = mapped_column(ForeignKey("integration.sync_job.sync_job_id"))
    lms_record_id: Mapped[str] = mapped_column(String(50))
    exam_type: Mapped[str] = mapped_column(String(30))
    score: Mapped[Decimal]
    max_score: Mapped[Decimal]
    exam_date: Mapped[datetime]
    assessment_id: Mapped[int | None] = mapped_column(ForeignKey("integration.assessment.assessment_id"))


class Assessment(Base):
    """Задание плана контроля дисциплины (V4): срок сдачи нужен для доли сданных заданий (FR-06)."""

    __tablename__ = "assessment"
    __table_args__ = {"schema": "integration"}

    assessment_id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("academic.subject.subject_id"))
    sync_job_id: Mapped[int] = mapped_column(ForeignKey("integration.sync_job.sync_job_id"))
    lms_assessment_id: Mapped[str] = mapped_column(String(50))
    assessment_type: Mapped[str] = mapped_column(String(30))
    due_at: Mapped[datetime]
    weight: Mapped[Decimal]


class SyncError(Base):
    """Отбракованная запись LMS (FR-03), таблица из V3."""

    __tablename__ = "sync_error"
    __table_args__ = {"schema": "integration"}

    sync_error_id: Mapped[int] = mapped_column(primary_key=True)
    sync_job_id: Mapped[int] = mapped_column(ForeignKey("integration.sync_job.sync_job_id"))
    lms_record_id: Mapped[str | None] = mapped_column(String(50))
    reason: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
