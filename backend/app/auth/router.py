"""Локальный вход по паролю для MVP (FR-23)."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal, get_args

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select

from app.auth.access import ACADEMIC_ROLES, AppUser, CurrentStaff, DbSession
from app.core.config import get_settings
from app.core.errors import ProblemException
from app.core.schemas import PROBLEM_RESPONSES
from app.risk_cases.transitions import RiskCaseStatus

router = APIRouter(tags=["Auth"])
hasher = PasswordHasher()
# Для неизвестного логина тоже выполняем проверку Argon2.
_dummy_hash = hasher.hash(secrets.token_urlsafe(32))
TOKEN_SECONDS = 1800


class LoginRequest(BaseModel):
    login: str = Field(min_length=1, max_length=50)
    password: SecretStr = Field(min_length=1)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str
    expires_in: int


def issue_token(user_id: int) -> str:
    now = datetime.now(UTC)
    return jwt.encode({"sub": str(user_id), "iat": now, "exp": now + timedelta(seconds=TOKEN_SECONDS)},
                      get_settings().jwt_secret.get_secret_value(), algorithm="HS256")


@router.post("/auth/login", operation_id="login", summary="Вход сотрудника по паролю",
             responses=PROBLEM_RESPONSES(400, 401))
def login(body: LoginRequest, db: DbSession, response: Response) -> TokenResponse:
    user = db.scalar(select(AppUser).where(AppUser.login == body.login))
    try:
        hasher.verify(user.password_hash if user else _dummy_hash, body.password.get_secret_value())
    except (InvalidHashError, VerificationError):
        user = None
    if not user or not user.is_active:
        raise ProblemException(401, "Неверный логин или пароль")
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(access_token=issue_token(user.user_id), token_type="bearer",
                         expires_in=TOKEN_SECONDS)


Permission = Literal["students.read", "risk_groups.read", "risk_cases.read", "metrics.read",
                     "reports.create", "notifications.read", "sync.read", "sync.create",
                     "predictions.recalculate"]


class StaffProfile(BaseModel):
    staff_id: int
    full_name: str
    role: Literal["TEACHER", "DEAN_OFFICE", "ADMIN"]
    permissions: list[Permission]
    case_statuses: list[RiskCaseStatus]


@router.get("/auth/me", operation_id="getCurrentStaff", summary="Сотрудник и доступные разделы",
            responses=PROBLEM_RESPONSES(401))
def get_current_staff(staff: CurrentStaff, response: Response) -> StaffProfile:
    # Только подсказки для интерфейса. API проверяет роль и область данных на каждом запросе.
    statuses: list[RiskCaseStatus] = []
    permissions: list[Permission] = ["notifications.read"]
    if staff.role in ACADEMIC_ROLES:
        statuses = (["ESCALATED", "RESOLVED"] if staff.role == "DEAN_OFFICE"
                    else list(get_args(RiskCaseStatus)))
        permissions.extend(["students.read", "risk_groups.read", "risk_cases.read", "metrics.read",
                            "reports.create"])
    elif staff.role == "ADMIN":
        permissions.extend(["sync.read", "sync.create", "predictions.recalculate"])
    response.headers["Cache-Control"] = "no-store"
    return StaffProfile(staff_id=staff.staff_id, full_name=staff.full_name, role=staff.role,
                        permissions=permissions, case_statuses=statuses)
