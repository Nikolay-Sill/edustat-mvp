"""ORM-модели схемы analytics (миграции V1, V2)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, ForeignKey, SmallInteger, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ModelVersion(Base):
    """Версия модели прогноза. NFR-17: ограничение ck_model_active_quality в БД не даёт
    активировать версию с ROC-AUC ниже 0,80; активной может быть только одна версия."""

    __tablename__ = "model_version"
    __table_args__ = {"schema": "analytics"}

    model_version_id: Mapped[int] = mapped_column(primary_key=True)
    algorithm: Mapped[str] = mapped_column(String(50))
    version: Mapped[str] = mapped_column(String(20))
    roc_auc: Mapped[Decimal]
    is_active: Mapped[bool] = mapped_column(server_default="false")


class Prediction(Base):
    """Прогноз по паре «студент — дисциплина» (FR-07). Строки не перезаписываются: каждый расчёт —
    новая строка с версией модели, так хранится история прогнозов (FR-10)."""

    __tablename__ = "prediction"
    __table_args__ = {"schema": "analytics"}

    prediction_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    student_id: Mapped[int]
    subject_id: Mapped[int]
    model_version_id: Mapped[int] = mapped_column(ForeignKey("analytics.model_version.model_version_id"))
    risk_probability: Mapped[Decimal]
    risk_level: Mapped[str] = mapped_column(String(10))
    predicted_grade: Mapped[Decimal | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class PredictionFactor(Base):
    """Один из трёх главных факторов прогноза (FR-09, таблица из миграции V2)."""

    __tablename__ = "prediction_factor"
    __table_args__ = {"schema": "analytics"}

    prediction_id: Mapped[int] = mapped_column(ForeignKey("analytics.prediction.prediction_id"),
                                               primary_key=True)
    rank: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    factor: Mapped[str] = mapped_column(String(50))
    value: Mapped[Decimal]
    unit: Mapped[str | None] = mapped_column(String(10))
