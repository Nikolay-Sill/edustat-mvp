"""Приёмка этапа 6 на реальной схеме PostgreSQL."""

from datetime import UTC, datetime, timedelta
from itertools import product

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.academic.models import StaffSubject, Student
from app.analytics.models import ModelVersion, Prediction
from app.auth.access import AppUser
from app.core.errors import ProblemException
from app.notifications.models import Notice
from app.risk_cases.models import Case
from app.risk_cases.service import apply_predictions, remind_overdue
from app.risk_cases.transitions import transition
from scripts.seed_users import seed_users
from tests.test_access import sign_in
from tests.test_contract import API, assert_matches, response_schema

CASES = API + "/risk-cases"
NOTICES = API + "/notifications"
STATES = ["NEW", "IN_PROGRESS", "ESCALATED", "RESOLVED", "FALSE_POSITIVE"]


@pytest.mark.parametrize(("source", "target"), list(product(STATES, repeat=2)))
def test_matrix(source, target):
    """FR-14 – FR-17: все 25 комбинаций из таблицы 4.2."""
    allowed = {("NEW", "IN_PROGRESS"), ("NEW", "FALSE_POSITIVE"),
               ("IN_PROGRESS", "ESCALATED"), ("IN_PROGRESS", "FALSE_POSITIVE"),
               ("IN_PROGRESS", "RESOLVED"), ("ESCALATED", "RESOLVED")}
    case = Case(status=source)
    if (source, target) in allowed:
        transition(case, target, comment="Обоснование")
        assert case.status == target
        assert bool(case.closed_at) == (target in {"RESOLVED", "FALSE_POSITIVE"})
    else:
        with pytest.raises(ProblemException) as exc:
            transition(case, target)
        assert exc.value.status == 409 and case.status == source


@pytest.fixture
def accounts(db, seeded):
    return seed_users(db)


@pytest.fixture
def predict(db, accounts, anonymous):
    sign_in(anonymous, accounts)
    student, subject = db.execute(
        select(Student.student_id, StaffSubject.subject_id)
        .join(StaffSubject, Student.group_id == StaffSubject.group_id)
        .join(AppUser, AppUser.staff_id == StaffSubject.staff_id)
        .where(AppUser.login == "smirnov").limit(1)).one()
    model = ModelVersion(algorithm="demo", version="1", roc_auc=0.85)
    db.add(model)
    db.flush()

    def save(level="HIGH"):
        row = Prediction(student_id=student, subject_id=subject, model_version_id=model.model_version_id,
                         risk_level=level, risk_probability={"HIGH": 0.9, "MEDIUM": 0.32, "LOW": 0.1}[level])
        db.add(row)
        db.flush()
        apply_predictions(db, [row.prediction_id])
        db.flush()
        return row

    return save


def test_high_and_notifications(anonymous, db, predict, accounts):
    """FR-13, US-02, FR-24: один случай и уведомление, доступ только получателю."""
    first = predict()
    case = db.scalars(select(Case)).one()
    notice = db.scalars(select(Notice)).one()
    assert case.status == "NEW" and notice.staff_id == case.staff_id
    assert notice.created_at - first.created_at <= timedelta(minutes=15)
    assert case.prediction_id == first.prediction_id
    second = predict()
    assert db.scalars(select(Case)).one().prediction_id == second.prediction_id
    page = anonymous.get(CASES + "?status=NEW&size=1").json()
    assert_matches(page, response_schema("/risk-cases", "200"))
    assert page["total_elements"] == 1
    inbox = anonymous.get(NOTICES).json()
    assert_matches(inbox, response_schema("/notifications", "200"))
    assert [n["type"] for n in inbox["items"]] == ["RISK_DETECTED"]
    url = f"{NOTICES}/{notice.notification_id}"
    assert anonymous.patch(url, json={"is_read": True}).status_code == 204
    assert anonymous.get(NOTICES + "?unread_only=true").json()["items"] == []
    sign_in(anonymous, accounts, "petrova")
    assert not anonymous.get(NOTICES).json()["items"]
    assert anonymous.patch(url, json={"is_read": False}).status_code == 404
    assert not anonymous.get(CASES).json()["items"]
    assert anonymous.patch(f"{CASES}/{case.risk_case_id}", json={"status": "IN_PROGRESS"}).status_code == 403
    sign_in(anonymous, accounts, "orlov")
    assert anonymous.get(CASES).status_code == 403


def test_escalation(anonymous, db, predict, accounts):
    """FR-14, FR-15, FR-16: от назначения меры до решения деканата без потери комментария."""
    predict()
    case = db.scalars(select(Case)).one()
    url = f"{CASES}/{case.risk_case_id}"
    sign_in(anonymous, accounts, "volkov")
    assert not anonymous.get(CASES).json()["items"]
    assert anonymous.patch(url, json={"status": "RESOLVED"}).status_code == 403
    sign_in(anonymous, accounts)
    wrong = anonymous.patch(url, json={"status": "ESCALATED"})
    assert wrong.status_code == 409 and wrong.json()["trace_id"]
    assert anonymous.patch(url, json={"status": "IN_PROGRESS", "measure": "Разбор"}).status_code == 200
    predict()
    assert case.status == "IN_PROGRESS" and case.measure == "Разбор"
    assert anonymous.patch(url, json={"status": "ESCALATED", "comment": " "}).status_code == 400
    assert anonymous.patch(url, json={"status": "ESCALATED", "comment": "Нет работ"}).status_code == 200
    predict("LOW")
    assert anonymous.patch(url, json={"status": "RESOLVED"}).status_code == 403
    sign_in(anonymous, accounts, "volkov")
    assert anonymous.get(CASES).json()["items"][0]["comment"] == "Нет работ"
    assert anonymous.get(NOTICES).json()["items"][0]["type"] == "RISK_ESCALATED"
    assert anonymous.patch(url, json={"status": "RESOLVED"}).status_code == 400
    result = anonymous.patch(url, json={"status": "RESOLVED", "comment": "Пересдача"}).json()
    assert result["closed_at"] and result["status"] == "RESOLVED"
    assert result["comment"] == "Нет работ" and result["dean_decision"] == "Пересдача"
    assert anonymous.get(CASES + "?status=RESOLVED").json()["items"] == [result]
    assert not anonymous.get(CASES + "?status=ESCALATED").json()["items"]
    assert anonymous.get(url).json() == result
    assert result["allowed_transitions"] == []
    assert anonymous.patch(url, json={"status": "RESOLVED", "comment": "Правка"}).status_code == 403
    sign_in(anonymous, accounts)
    assert anonymous.get(CASES).json()["items"][0] == result


def test_false_positive(anonymous, db, predict):
    """FR-17, US-02: обратная связь, повторное открытие только после снижения риска."""
    predict()
    case = db.scalars(select(Case)).one()
    url = f"{CASES}/{case.risk_case_id}"
    for data in [{}, {"comment": " "}, {"comment": ""}]:
        bad = anonymous.patch(url, json={"status": "FALSE_POSITIVE", **data})
        assert bad.status_code == 400 and "комментарий" in bad.json()["detail"]
        assert bad.headers["content-type"] == "application/problem+json"
    assert anonymous.patch(url, json={"status": "FALSE_POSITIVE", "comment": "Сдал"}).status_code == 200
    predict()
    assert db.scalars(select(Case)).one().closed_at
    assert db.scalar(text("SELECT status FROM analytics.risk_case_feedback")) == "FALSE_POSITIVE"
    predict("MEDIUM")
    predict()
    assert len(db.scalars(select(Case)).all()) == len(db.scalars(select(Notice)).all()) == 2


@pytest.mark.parametrize("level", ["LOW", "MEDIUM"])
def test_auto_close_and_reminder(db, predict, level):
    """FR-13, FR-14, FR-15: однократное напоминание и автозакрытие только из работы."""
    predict()
    case = db.scalars(select(Case)).one()
    predict(level)
    assert case.status == "NEW"
    predict()
    transition(case, "IN_PROGRESS")
    remind_overdue(db)
    assert case.reminded_at is None
    case.in_progress_at = datetime.now(UTC) - timedelta(days=14)
    remind_overdue(db)
    remind_overdue(db)
    assert db.scalars(select(Notice).filter_by(type="RISK_CASE_OVERDUE")).one()
    predict(level)
    assert case.closed_at and case.status == "RESOLVED"
    assert db.scalar(text("SELECT status FROM analytics.risk_case_feedback")) == "RESOLVED"


def test_unique_open_pair(db, predict):
    """FR-13, US-02: база отклоняет второй открытый случай даже для другого прогноза."""
    first = predict()
    predict()
    case = db.scalars(select(Case)).one()
    with pytest.raises(IntegrityError, match="uq_open_risk_case_pair"), db.begin_nested():
        db.add(Case(prediction_id=first.prediction_id, student_id=case.student_id,
                    subject_id=case.subject_id, staff_id=case.staff_id))
        db.flush()
