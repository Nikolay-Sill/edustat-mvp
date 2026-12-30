"""Схемы запросов и ответов: повторяют Prediction, RiskFactor, GroupMetrics и тело
POST /predictions/recalculate из edustat-openapi.yaml."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

RiskLevel = Literal["LOW", "MEDIUM", "HIGH"]
FactorUnit = Literal["ratio", "count", "percent", "hours"]


class RiskFactor(BaseModel):
    factor: str = Field(examples=["activity_drop_14d"])
    value: float = Field(examples=[-0.62])
    unit: FactorUnit | None = None


class Prediction(BaseModel):
    prediction_id: int
    student_id: int
    subject_id: int
    risk_probability: float = Field(ge=0, le=1)
    risk_level: RiskLevel
    # Модель оценку не предсказывает: поле не nullable в спецификации, поэтому пустое не отдаётся
    predicted_grade: float | None = Field(None, ge=2, le=5)
    model_version: str | None = Field(None, examples=["catboost-1.1"])
    top_factors: list[RiskFactor] = Field(
        default_factory=list, max_length=3,
        description="Три фактора, сильнее всего повлиявшие на прогноз (FR-09)")
    created_at: datetime


class RiskGroupItem(BaseModel):
    student_id: int
    full_name: str
    group_name: str
    subject_id: int
    subject_name: str
    risk_probability: float
    risk_level: RiskLevel
    predicted_grade: float | None = None
    risk_case_id: int | None = None
    top_factors: list[RiskFactor] = Field(max_length=3)
    calculated_at: datetime


class PredictionList(BaseModel):
    items: list[Prediction]


class RiskDistribution(BaseModel):
    LOW: int = 0
    MEDIUM: int = 0
    HIGH: int = 0


class WeeklyMetric(BaseModel):
    week_start: date
    avg_score_pct: float | None = None
    avg_actions_per_student: float


class GroupMetrics(BaseModel):
    weekly_metrics: list[WeeklyMetric]
    group_id: int
    students_total: int
    avg_score_pct: float | None = Field(None, description="Средний балл в процентах от максимума")
    # В OULAD нет длительности сессий (duration_sec = NULL), часы посчитать нельзя — поле не отдаётся
    # (docs/deviations.md, пп. 5 и 19)
    avg_hours_in_lms_week: float | None = None
    risk_distribution: RiskDistribution
    calculated_at: datetime | None = None


class RecalculateRequest(BaseModel):
    group_id: int | None = None
    subject_id: int | None = None


class RecalculateAccepted(BaseModel):
    task_id: uuid.UUID
