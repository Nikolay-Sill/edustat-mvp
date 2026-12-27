"""Создать локальные учётные записи демо-сотрудников после scripts.seed."""

import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.academic.models import Staff
from app.auth.access import AppUser
from app.auth.router import hasher
from app.core.db import get_sessionmaker
from scripts.seed import STAFF


def seed_users(db: Session) -> dict[str, str]:
    created = {}
    for _, email, _, _ in STAFF:
        staff = db.scalar(select(Staff).where(Staff.email == email))
        if not staff:
            raise RuntimeError("Сначала выполните python -m scripts.seed")
        if db.scalar(select(AppUser).where(AppUser.staff_id == staff.staff_id)):
            continue
        login = email.split("@")[0]
        password = secrets.token_urlsafe(18)
        db.add(AppUser(staff_id=staff.staff_id, login=login, password_hash=hasher.hash(password)))
        created[login] = password
    db.commit()
    return created


if __name__ == "__main__":
    with get_sessionmaker()() as session:
        for login, password in seed_users(session).items():
            print(f"{login}: {password}")
