"""ORM-модели схемы analytics (миграция V1)."""

from decimal import Decimal

from sqlalchemy import String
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
