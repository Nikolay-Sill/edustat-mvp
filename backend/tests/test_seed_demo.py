"""Воспроизводимость показа и границы сброса. Рабочие и демонстрационные БД не требуются."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text

from app.academic.models import StaffSubject, Student, StudyGroup
from app.analytics.models import ModelVersion, Prediction
from app.core.config import get_settings
from app.notifications.models import Notice
from app.reporting.models import Job
from app.risk_cases.models import Case
from app.risk_cases.service import remind_overdue
from scripts import demo_scenarios
from scripts import seed_demo as demo
from scripts.demo_scenarios import advance
from scripts.seed_users import seed_users


@pytest.mark.parametrize("days", [1, 20])
def test_prepare_demo(db, seeded, days):
    """FR-04, FR-07, FR-10, FR-13, FR-16, FR-21. Копия с четырьмя группами и учебными прогнозами."""
    seed_users(db)
    users = demo_scenarios.people(db)
    teacher = users["petrova"].staff_id
    for group, name in zip(db.scalars(select(StudyGroup).order_by(StudyGroup.group_id)),
                           demo_scenarios.GROUPS, strict=True):
        group.group_name = name
    model = ModelVersion(algorithm="demo", version="1", roc_auc=0.85)
    db.add(model)
    db.flush()
    pairs = db.execute(select(Student.student_id, StaffSubject.subject_id)
                       .join(StaffSubject, Student.group_id == StaffSubject.group_id)
                       .where(StaffSubject.staff_id == teacher)).all()
    for student, subject in pairs:
        p = Prediction(student_id=student, subject_id=subject, model_version_id=model.model_version_id,
                       risk_level="HIGH", risk_probability=0.8,
                       created_at=datetime.now(UTC) - timedelta(days=days))
        db.add(p)
        db.flush()
        db.add(Case(staff_id=teacher, prediction_id=p.prediction_id, student_id=student, subject_id=subject))
    db.flush()
    before = db.execute(select(Prediction.prediction_id, Prediction.risk_probability)
                        .order_by(Prediction.prediction_id)).all()
    demo_scenarios.prepare(db)
    db.flush()
    assert before == db.execute(select(Prediction.prediction_id, Prediction.risk_probability)
                                .order_by(Prediction.prediction_id)).all()
    assert Counter(db.scalars(select(Case.status))) == dict(
        NEW=len(pairs)-30, IN_PROGRESS=10, ESCALATED=7, RESOLVED=8, FALSE_POSITIVE=5)
    assert set(db.execute(select(Job.staff_id, Job.report_type)).all()) == {
        (teacher, "GROUP_PERFORMANCE"), (users["volkov"].staff_id, "RISK_SUMMARY")}
    for login, count in (("orlov", 2), ("volkov", 7), ("petrova", 1 + int(days >= 14))):
        notices = db.scalars(select(Notice).filter_by(staff_id=users[login].staff_id)).all()
        assert sum(not n.is_read for n in notices) == count < len(notices)
        assert len({(n.link, n.type) for n in notices}) == len(notices)


def test_scenarios(db, objects):
    """FR-13, FR-14, FR-15, FR-16, FR-17. Меры, решения, комментарии и адресаты уведомлений."""
    _, case = objects
    seed_users(db)
    before = db.get(Prediction, case.prediction_id).risk_probability
    now = datetime.now(UTC)
    results = []
    for index in range(30):
        with db.begin_nested() as tx:
            advance(db, case, index, now - timedelta(days=20), now)
            db.flush()
            results.append(case.status)
            if case.status in ("ESCALATED", "FALSE_POSITIVE") or case.dean_decision:
                assert case.comment
            if case.status != "FALSE_POSITIVE":
                assert case.measure and case.created_at <= case.in_progress_at
            if case.closed_at:
                assert case.closed_at >= (case.in_progress_at or case.created_at)
            assert bool(case.dean_decision) == (17 <= index < 21)
            if case.dean_decision:
                assert case.dean_decision != case.comment
            remind_overdue(db)
            remind_overdue(db)
            messages = db.scalars(select(Notice)).all()
            assert len(messages) == int(10 <= index < 21 or index == 0)
            for msg in messages:
                assert msg.link == f"/risk-cases/{case.risk_case_id}"
                if index == 0:
                    assert msg.type == "RISK_CASE_OVERDUE" and msg.staff_id == case.staff_id
                else:
                    assert msg.type == "RISK_ESCALATED" and msg.staff_id != case.staff_id
            assert db.get(Prediction, case.prediction_id).risk_probability == before
            tx.rollback()
    assert Counter(results) == dict(IN_PROGRESS=10, ESCALATED=7, RESOLVED=8, FALSE_POSITIVE=5)


@pytest.mark.parametrize("name", ["edustat", "edustat_test", "postgres", "edustat_demo_template"])
def test_protected_names(name):
    """FR-24. Операция удаления ограничена собственными временными БД."""
    with pytest.raises(RuntimeError):
        demo.drop_temporary(None, name, 1)


def test_refuse_wrong_connection(monkeypatch):
    """FR-24. Ошибочная конфигурация не должна указывать на тестовую или удалённую БД."""
    cfg = get_settings()
    for url in ("localhost/edustat_test", "localhost/edustat_demo", "remote/edustat",
                "localhost/edustat?host=remote"):
        monkeypatch.setattr(cfg, "database_url", "postgresql+psycopg://" + url)
        with pytest.raises(RuntimeError):
            demo.source_url()


def test_owned_files_only(tmp_path, monkeypatch):
    """FR-21. Удаляются только файлы отчётов прежней демо-базы."""
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    folder = tmp_path / "123"
    folder.mkdir()
    xlsx = folder / f"{uuid4()}.xlsx"
    xlsx.touch()
    other = folder / "архив.xlsx"
    other.touch()
    with pytest.raises(RuntimeError):
        demo.remove_files(tmp_path)
    demo.remove_files(folder)
    assert other.is_file() and not xlsx.exists()


def test_reset_twice_and_failed_build(engine, tmp_path, monkeypatch):
    """FR-10, FR-21, FR-24. Смена БД в PostgreSQL, откат при ошибке сборки и защита эталона."""
    # Независимые пустые базы с уникальными именами на тестовом сервере.
    token = uuid4().hex
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    monkeypatch.setattr(demo, "SOURCE", "template0")
    monkeypatch.setattr(demo, "TEMPLATE", "test_reference_" + token)
    monkeypatch.setattr(demo, "DEMO", "test_demo_" + token)
    monkeypatch.setattr(demo, "prepare", lambda db: db.execute(text("CREATE TABLE sample AS SELECT 1 AS n")))
    monkeypatch.setattr(demo, "inventory", lambda db: {"n": db.scalar(text("SELECT n FROM sample"))})

    def verify(factory, expected):
        with factory() as db:
            assert demo.inventory(db) == expected == {"n": 1}

    monkeypatch.setattr(demo, "restore", verify)
    admin = create_engine(engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as control:
        conn = control.connection.driver_connection
        try:
            demo.build(conn, engine.url, demo.TEMPLATE)
            demo.build(conn, engine.url, demo.DEMO)
            original = demo.managed(conn, demo.TEMPLATE)
            with pytest.raises(RuntimeError, match="уже существует"):
                demo.build(conn, engine.url, demo.TEMPLATE)
            for _ in range(2):
                oid, _ = demo.managed(conn, demo.DEMO)
                with demo.sessions(engine.url, demo.DEMO, oid) as factory, factory.begin() as db:
                    assert db.scalar(text("SELECT n FROM sample")) == 1
                    db.execute(text("UPDATE sample SET n=2"))
                    with pytest.raises(RuntimeError, match="подключения"):
                        demo.build(conn, engine.url, demo.DEMO)
                with monkeypatch.context() as patch:
                    patch.setattr(demo, "restore", lambda *_: demo.require(False, "Ошибка сборки"))
                    with pytest.raises(RuntimeError, match="Ошибка сборки"):
                        demo.build(conn, engine.url, demo.DEMO)
                assert demo.managed(conn, demo.DEMO)[0] == oid
                with demo.sessions(engine.url, demo.DEMO, oid) as factory, factory() as db:
                    assert db.scalar(text("SELECT n FROM sample")) == 2
                demo.build(conn, engine.url, demo.DEMO)
                assert demo.managed(conn, demo.TEMPLATE) == original
                assert len(list(tmp_path.iterdir())) == 1
            demo.execute(conn, "COMMENT ON DATABASE {} IS NULL", demo.DEMO)
            with pytest.raises(RuntimeError, match="не принадлежит"):
                demo.build(conn, engine.url, demo.DEMO)
        finally:
            for name in ("test_demo_" + token, "test_reference_" + token):
                demo.execute(conn, "DROP DATABASE IF EXISTS {}", name)
    admin.dispose()
