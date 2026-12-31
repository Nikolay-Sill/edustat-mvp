from datetime import datetime

from sqlalchemy import BigInteger, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Case(Base):
    __tablename__ = "risk_case"
    __table_args__ = {"schema": "analytics"}

    risk_case_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    prediction_id: Mapped[int] = mapped_column(BigInteger)
    student_id: Mapped[int]
    subject_id: Mapped[int]
    staff_id: Mapped[int]
    status: Mapped[str] = mapped_column(default="NEW")
    measure: Mapped[str | None]
    comment: Mapped[str | None]
    dean_decision: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    closed_at: Mapped[datetime | None]
    in_progress_at: Mapped[datetime | None]
    reminded_at: Mapped[datetime | None]


def dean_visible():
    """FR-16. Только деканат оставляет решение при закрытии эскалации."""
    return ((Case.status == "ESCALATED")
            | ((Case.status == "RESOLVED") & Case.dean_decision.is_not(None)))
