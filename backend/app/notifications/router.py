from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import select, update

from app.auth.access import CurrentStaff, DbSession
from app.core.errors import ProblemException
from app.core.schemas import PROBLEM_RESPONSES
from app.notifications.models import Notice

router = APIRouter(tags=["Notifications"])


class Notification(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    notification_id: int
    type: Literal["RISK_DETECTED", "RISK_CASE_OVERDUE", "RISK_ESCALATED", "REPORT_READY", "SYNC_FAILED",
                  "PREDICTION_FAILED", "PREDICTION_COMPLETED"]
    title: str
    body: str | None
    link: str | None
    created_at: datetime
    is_read: bool


class NotificationList(BaseModel):
    items: list[Notification]


class ReadUpdate(BaseModel):
    is_read: StrictBool


@router.get("/notifications", operation_id="listNotifications", summary="Мои уведомления",
            response_model_exclude_none=True, responses=PROBLEM_RESPONSES(401))
def list_notifications(db: DbSession, staff: CurrentStaff, unread_only: bool = False) -> NotificationList:
    stmt = select(Notice).where(Notice.staff_id == staff.staff_id)
    if unread_only:
        stmt = stmt.where(~Notice.is_read)
    return NotificationList(items=db.scalars(stmt.order_by(Notice.created_at.desc(),
                                                           Notice.notification_id.desc())).all())


@router.patch("/notifications/{notification_id}", operation_id="markNotificationRead",
              summary="Изменить отметку о прочтении", status_code=204, responses=PROBLEM_RESPONSES(401, 404))
def mark_read(notification_id: int, data: ReadUpdate, db: DbSession, staff: CurrentStaff) -> None:
    found = db.scalar(update(Notice).where(Notice.notification_id == notification_id,
                                           Notice.staff_id == staff.staff_id)
                      .values(is_read=data.is_read).returning(Notice.notification_id))
    if found is None:
        raise ProblemException(404, "Уведомление не найдено")
    db.commit()
