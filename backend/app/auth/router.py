"""Локальный вход по паролю для MVP (FR-23)."""

import secrets
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select

from app.auth.access import AppUser, DbSession
from app.core.config import get_settings
from app.core.errors import ProblemException
from app.core.schemas import PROBLEM_RESPONSES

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
