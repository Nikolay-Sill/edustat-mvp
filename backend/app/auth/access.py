"""JWT идентифицирует учётную запись. Роль и закрепления читаются из БД на каждый запрос."""

from typing import Annotated

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.academic.models import Staff, StaffSubject
from app.core.config import get_settings
from app.core.db import Base, get_db
from app.core.errors import ProblemException


class AppUser(Base):
    __tablename__ = "app_user"
    __table_args__ = {"schema": "auth"}

    user_id: Mapped[int] = mapped_column(primary_key=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("academic.staff.staff_id"), unique=True)
    login: Mapped[str] = mapped_column(String(50), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(server_default="true")


bearer = HTTPBearer(auto_error=False, scheme_name="bearerAuth", bearerFormat="JWT")
DbSession = Annotated[Session, Depends(get_db)]


def current_staff(db: DbSession,
                  credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Staff:
    if not credentials:
        raise ProblemException(401, "Требуется токен доступа")
    try:
        claims = jwt.decode(credentials.credentials, get_settings().jwt_secret.get_secret_value(),
                            algorithms=["HS256"], options={"require": ["exp", "iat", "sub"]})
        user_id = int(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError) as exc:
        raise ProblemException(401, "Токен недействителен или истёк") from exc
    staff = db.scalar(select(Staff).join(AppUser).where(AppUser.user_id == user_id, AppUser.is_active))
    if staff is None:
        raise ProblemException(401, "Учётная запись недоступна")
    return staff


CurrentStaff = Annotated[Staff, Depends(current_staff)]


# FR-24, таблица 3.3. Общая проверка роли предшествует поиску конкретного объекта.
ACADEMIC_ROLES = ("TEACHER", "DEAN_OFFICE")
STAFF_ROLES = (*ACADEMIC_ROLES, "ADMIN")


def require_academic_access(staff: CurrentStaff) -> Staff:
    if staff.role not in ACADEMIC_ROLES:
        raise ProblemException(403, "Нет доступа к данным успеваемости")
    return staff


AcademicStaff = Annotated[Staff, Depends(require_academic_access)]


def require_admin(staff: CurrentStaff) -> None:
    if staff.role != "ADMIN":
        raise ProblemException(403, "Требуется роль администратора")


def assignments(staff: Staff, group_id: int | None = None, subject_id: int | None = None):
    stmt = select(StaffSubject.group_id, StaffSubject.subject_id).where(
        StaffSubject.staff_id == staff.staff_id)
    if group_id is not None:
        stmt = stmt.where(StaffSubject.group_id == group_id)
    if subject_id is not None:
        stmt = stmt.where(StaffSubject.subject_id == subject_id)
    return stmt


def check_access(db: Session, staff: Staff, group_id: int | None, subject_id: int | None = None) -> None:
    if staff.role == "TEACHER" and not db.scalar(select(assignments(staff, group_id, subject_id).exists())):
        raise ProblemException(403, "Нет доступа к группе")
