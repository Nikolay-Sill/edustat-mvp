from datetime import datetime

from sqlalchemy import BigInteger, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Notice(Base):
    __tablename__ = "notification"
    __table_args__ = {"schema": "notification"}

    notification_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    staff_id: Mapped[int]
    type: Mapped[str]
    title: Mapped[str]
    body: Mapped[str | None]
    link: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    is_read: Mapped[bool] = mapped_column(default=False)
