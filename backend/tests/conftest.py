"""Общие фикстуры тестов.

Тестовая база edustat_test пересоздаётся один раз за запуск pytest и проходит те же миграции
db/migrations, что и рабочая: тесты проверяют настоящую схему, а не create_all из ORM.
Каждый тест работает внутри транзакции, которая откатывается в конце, так что тесты
не влияют друг на друга.
"""

import re
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.academic.models import Staff, StaffSubject, Student
from app.analytics.models import ModelVersion, Prediction
from app.auth.access import AppUser
from app.auth.router import issue_token
from app.core.config import get_settings
from app.core.db import get_db, get_session_factory
from app.main import app
from app.risk_cases.models import Case

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "db" / "migrations"
OPENAPI_PATH = REPO_ROOT / "docs" / "specs" / "edustat-openapi.yaml"


def migration_files() -> list[Path]:
    """V1__…, V2__…, … по номеру версии (V10 после V9, а не после V1)."""
    files = MIGRATIONS_DIR.glob("V*__*.sql")
    return sorted(files, key=lambda p: int(re.match(r"V(\d+)__", p.name).group(1)))


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    url = make_url(get_settings().test_database_url)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    except OperationalError as exc:
        pytest.exit(f"Нет подключения к PostgreSQL ({url.host}:{url.port}). "
                    f"Запустите: docker compose up -d db\n{exc}", returncode=2)
    finally:
        admin.dispose()

    test_engine = create_engine(url)
    with test_engine.begin() as conn:
        for path in migration_files():
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    yield test_engine
    test_engine.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    """Сессия в транзакции с откатом. commit() внутри кода фиксирует только SAVEPOINT."""
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint",
                      expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def anonymous(db: Session, monkeypatch, tmp_path) -> Iterator[TestClient]:
    monkeypatch.setattr("app.main.clean_reports", lambda *args: None)
    monkeypatch.setattr("app.main.check_reminders", lambda: None)
    monkeypatch.setattr(get_settings(), "report_dir", tmp_path)
    app.dependency_overrides[get_session_factory] = lambda: lambda: nullcontext(db)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def role_client(db: Session, role: str) -> TestClient:
    """Отдельный клиент с настоящим JWT. Заголовки других ролей остаются без изменений."""
    if role == "TEACHER":
        staff = db.scalar(select(Staff).filter_by(email="smirnov@edu.example.ru"))
    else:
        staff = Staff(full_name="Тест", email=f"test-{role}@example.org", department="Тест",
                      role=role, keycloak_user_id=uuid.uuid4())
        db.add(staff)
        db.flush()
    user = AppUser(staff_id=staff.staff_id, login=f"test-{role}", password_hash="!")
    db.add(user)
    db.flush()
    return TestClient(app, headers={"Authorization": f"Bearer {issue_token(user.user_id)}"})


@pytest.fixture
def teacher_client(anonymous, db, seeded):
    return role_client(db, "TEACHER")


@pytest.fixture
def dean_client(anonymous, db):
    return role_client(db, "DEAN_OFFICE")


@pytest.fixture
def admin_client(anonymous, db):
    return role_client(db, "ADMIN")


@pytest.fixture
def seeded(db: Session) -> dict[str, int]:
    """Справочники из scripts/seed.py (4 группы, 5 дисциплин, 30 демо-студентов)."""
    from scripts.seed import seed

    return seed(db)


@pytest.fixture
def objects(db, seeded):
    teacher, group, subject, student = db.execute(
        select(Staff.staff_id, StaffSubject.group_id, StaffSubject.subject_id, Student.student_id)
        .join(StaffSubject, StaffSubject.staff_id == Staff.staff_id)
        .join(Student, Student.group_id == StaffSubject.group_id)
        .where(Staff.email == "smirnov@edu.example.ru").limit(1)).one()
    model = ModelVersion(algorithm="demo", version="1", roc_auc=0.85)
    db.add(model)
    db.flush()
    prediction = Prediction(student_id=student, subject_id=subject, model_version_id=model.model_version_id,
                            risk_level="HIGH", risk_probability=0.9)
    db.add(prediction)
    db.flush()
    case = Case(prediction_id=prediction.prediction_id, staff_id=teacher, student_id=student,
                subject_id=subject, status="NEW")
    db.add(case)
    db.flush()
    return group, case
