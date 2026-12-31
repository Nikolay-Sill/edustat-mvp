"""Доступ и группа риска, этап 5."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import select, text

from app.academic.models import Student, StudyGroup, Subject
from app.analytics.models import ModelVersion, Prediction, PredictionFactor
from app.auth.access import AppUser
from app.core.config import get_settings
from app.main import app
from scripts.seed_users import seed_users
from tests.test_contract import API, _inline_refs, assert_matches, response_schema, spec

LOGIN = API + "/auth/login"
RISK = API + "/risk-groups"


@pytest.fixture
def accounts(db, seeded):
    return seed_users(db)


def sign_in(client, accounts, login="smirnov"):
    response = client.post(LOGIN, json={"login": login, "password": accounts[login]})
    assert response.status_code == 200
    client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    return response.json()


def test_login(anonymous, accounts, db):
    """FR-23: пароль Argon2, контракт ответа, срок JWT и блокировка уже вошедшего сотрудника."""
    assert not seed_users(db)
    user = db.scalar(select(AppUser).filter_by(login="smirnov"))
    assert user.password_hash.startswith("$argon2id$")
    body = sign_in(anonymous, accounts)
    schema = _inline_refs(spec()["paths"]["/auth/login"]["post"]["responses"]["200"])
    assert_matches(body, schema["content"]["application/json"]["schema"])
    claims = jwt.decode(body["access_token"], get_settings().jwt_secret.get_secret_value(),
                        algorithms=["HS256"])
    assert claims["exp"] - claims["iat"] == body["expires_in"] == 1800
    assert anonymous.get(RISK).status_code == 200
    user.is_active = False
    db.flush()
    assert anonymous.get(RISK).status_code == 401
    for login, password in [("smirnov", accounts["smirnov"]), ("orlov", "wrong"), ("missing", "wrong")]:
        response = anonymous.post(LOGIN, json={"login": login, "password": password})
        assert response.status_code == 401
        assert response.json()["detail"] == "Неверный логин или пароль"
    assert anonymous.post(LOGIN, json={"login": "orlov", "password": ""}).status_code == 400


def test_protected_routes(anonymous, accounts, db):
    """FR-23: только вход публичный. Просроченный JWT и неверная подпись дают 401."""
    for path, methods in app.openapi()["paths"].items():
        for method, operation in methods.items():
            if path == LOGIN:
                assert not operation.get("security")
                continue
            assert operation["security"] == [{"bearerAuth": []}]
            url = path.format(report_id="00000000-0000-0000-0000-000000000001", group_id=1,
                              student_id=1, risk_case_id=1, notification_id=1)
            assert anonymous.request(method, url, json={}).status_code == 401
    user_id = db.scalar(select(AppUser.user_id).filter_by(login="orlov"))
    past = datetime.now(UTC) - timedelta(hours=1)
    for key, seconds in [(get_settings().jwt_secret.get_secret_value(), 1800), ("x" * 32, 7200)]:
        token = jwt.encode({"iat": past, "exp": past + timedelta(seconds=seconds), "sub": str(user_id)},
                           key, algorithm="HS256")
        response = anonymous.get(RISK, headers={"Authorization": "Bearer " + token})
        assert response.status_code == 401
        assert_matches(response.json(), response_schema("/risk-groups", "401", "application/problem+json"))


@pytest.fixture
def sample(db, accounts):
    groups = {g.course: g.group_id for g in db.scalars(select(StudyGroup))}
    subjects = {s.subject_name: s.subject_id for s in db.scalars(select(Subject))}
    math = subjects["Математический анализ"]
    python = subjects["Программирование на Python"]
    a, b = db.scalars(select(Student.student_id).where(Student.group_id == groups[2])
                      .order_by(Student.full_name).limit(2))
    c = db.scalar(select(Student.student_id).where(Student.group_id == groups[3]))
    model = ModelVersion(algorithm="demo", version="1", roc_auc=0.85)
    db.add(model)
    db.flush()
    for student, subject, prob in [(a, math, 0.99), (a, math, 0.1), (b, math, 0.8),
                                   (a, python, 0.9), (c, math, 0.95)]:
        prediction = Prediction(student_id=student, subject_id=subject,
                                model_version_id=model.model_version_id,
                                risk_probability=prob, risk_level="HIGH" if prob >= 0.4 else "LOW")
        db.add(prediction)
        db.flush()
        for rank in [3, 1, 2]:
            db.add(PredictionFactor(prediction_id=prediction.prediction_id, rank=rank,
                                    factor=f"f{rank}", value=rank, unit="count"))
    db.flush()
    return groups[2], groups[3], math, python, a, b, c


def test_teacher_scope(anonymous, accounts, sample):
    """FR-12, FR-24, US-01: выдача ограничена закреплениями и отсортирована по убыванию риска."""
    group, _, math, _, a, b, _ = sample
    sign_in(anonymous, accounts)
    body = anonymous.get(RISK).json()
    assert_matches(body, response_schema("/risk-groups", "200"))
    assert body["total_elements"] == 2
    assert [(r["student_id"], r["subject_id"]) for r in body["items"]] == [(b, math), (a, math)]
    assert anonymous.get(RISK, params={"group_id": group, "subject_id": math}).json() == body
    assert anonymous.get(API + "/groups").json()["total_elements"] == 2
    assert anonymous.get(API + "/students").json()["total_elements"] == 14
    assert [s["subject_id"] for s in anonymous.get(API + "/subjects").json()["items"]] == [math]
    history = anonymous.get(f"{API}/students/{a}/predictions?only_last=false").json()["items"]
    assert [r["subject_id"] for r in history] == [math, math]
    metrics = anonymous.get(f"{API}/groups/{group}/metrics").json()
    assert metrics["risk_distribution"] == {"HIGH": 1, "MEDIUM": 0, "LOW": 1}


def test_forbidden(anonymous, accounts, sample):
    """FR-12, FR-24, US-01: незакреплённая группа и чужая дисциплина дают 403."""
    group, other, math, python, a, _, c = sample
    sign_in(anonymous, accounts)
    for query in [f"group_id={other}", f"subject_id={python}", f"group_id={group}&subject_id={python}"]:
        response = anonymous.get(f"{RISK}?{query}")
        assert response.status_code == 403
        assert response.json()["detail"] == "Нет доступа к группе"
        assert_matches(response.json(), response_schema("/risk-groups", "403", "application/problem+json"))
    for path in [f"/students/{c}", f"/students?group_id={other}", f"/groups/{other}/metrics",
                 f"/students/{a}/predictions?subject_id={python}",
                 f"/groups/{group}/metrics?subject_id={python}"]:
        assert anonymous.get(API + path).status_code == 403
    # Петрова ведёт Python в одной группе и другие предметы в другой.
    sign_in(anonymous, accounts, "petrova")
    assert anonymous.get(f"{RISK}?group_id={other}&subject_id={python}").status_code == 403


def test_risk_fields(anonymous, accounts, sample):
    """FR-12, US-01: вероятность, уровень, время расчёта и три фактора в порядке ранга."""
    sign_in(anonymous, accounts)
    rows = anonymous.get(RISK).json()["items"]
    assert [(row["risk_probability"], row["risk_level"]) for row in rows] == [(0.8, "HIGH"), (0.1, "LOW")]
    for row in rows:
        assert datetime.fromisoformat(row["calculated_at"]).tzinfo
        assert [f["factor"] for f in row["top_factors"]] == ["f1", "f2", "f3"]
        assert "predicted_grade" not in row


def test_filter_and_sort(anonymous, accounts, sample):
    """FR-12: фильтрация последнего прогноза, сортировка по ФИО и пагинация."""
    sign_in(anonymous, accounts)
    assert anonymous.get(RISK + "?risk_level=HIGH").json()["total_elements"] == 1
    page = anonymous.get(RISK + "?size=1&sort=full_name_asc").json()
    assert page["total_pages"] == 2 and page["items"][0]["student_id"] == sample[4]
    assert anonymous.get(RISK + "?page=3&size=1").json()["items"] == []
    for query in ["size=101", "page=0", "sort=unknown", "risk_level=unknown"]:
        assert anonymous.get(f"{RISK}?{query}").status_code == 400


def test_linked_case(anonymous, accounts, db, sample):
    """FR-12: оценка и идентификатор случая относятся к последнему прогнозу пары."""
    prediction = db.scalar(select(Prediction).filter_by(student_id=sample[5]))
    prediction.predicted_grade = 2.8
    staff = db.scalar(select(AppUser.staff_id).filter_by(login="smirnov"))
    case = db.scalar(text("""
        INSERT INTO analytics.risk_case (prediction_id, staff_id, student_id, subject_id)
        SELECT prediction_id, :staff, student_id, subject_id FROM analytics.prediction
        WHERE prediction_id = :prediction RETURNING risk_case_id
    """), {"prediction": prediction.prediction_id, "staff": staff})
    db.flush()
    sign_in(anonymous, accounts, "volkov")
    assert all(not row.get("risk_case_id") for row in anonymous.get(RISK).json()["items"])
    sign_in(anonymous, accounts, "smirnov")
    rows = anonymous.get(RISK).json()["items"]
    assert [row["student_id"] for row in rows if row.get("risk_case_id") == case] == [sample[5]]
    assert next(row for row in rows if row["student_id"] == sample[5])["predicted_grade"] == 2.8


def test_roles(anonymous, accounts, sample):
    """FR-24: деканат видит все пары, административные операции запрещены."""
    for login in ["volkov", "smirnov"]:
        sign_in(anonymous, accounts, login)
        if login == "volkov":
            assert anonymous.get(RISK).json()["total_elements"] == 4
        assert anonymous.get(API + "/sync-jobs").status_code == 403
        assert anonymous.post(API + "/sync-jobs", json={"lms_source": "oulad"}).status_code == 403
        assert anonymous.post(API + "/predictions/recalculate", json={}).status_code == 403
    sign_in(anonymous, accounts, "orlov")
    assert anonymous.get(API + "/sync-jobs").status_code == 200
    assert anonymous.get(RISK).status_code == 403
