"""Этап 4: прогноз и факторы (FR-07 – FR-10), состояние «Ошибка расчёта» (раздел 4.5, Рисунок 4.9),
методы listStudentPredictions, recalculatePredictions, getGroupMetrics.

Обученная модель не хранится в git, поэтому тесты обучают маленькую CatBoost на синтетических
признаках и регистрируют её как активную версию catboost-9.9. Данные — мини-набор oulad_mini
(tests/test_integration.py): курс DDD-2014J, пары студентов 1001 и 1002, задание TMA со сроком
день 10, действия в дни -3, 5, 12 и 25 («из будущего» при дате симуляции день 20).
"""

import logging
import math
import shutil
import uuid
from contextlib import nullcontext

import numpy as np
import pandas as pd
import pytest
from openapi_schema_validator import OAS30Validator
from sqlalchemy import select, text

from app.analytics import prediction
from app.analytics.features import FEATURE_UNITS, FEATURES, compute_features
from app.analytics.models import Prediction, PredictionFactor
from app.analytics.quality import Thresholds, risk_level
from app.analytics.registry import register_model_version
from app.analytics.repository import load_feature_inputs
from app.core.config import get_settings
from app.core.db import get_session_factory
from app.integration.connectors.oulad import OuladConnector
from app.integration.models import SUCCESS, SyncJob
from app.integration.router import get_connector, get_simulation_date
from app.main import app
from scripts.import_contingent import import_contingent
from tests.model_fixture import train_test_model
from tests.test_analytics import inputs
from tests.test_contract import _inline_refs, assert_matches, response_schema, spec
from tests.test_integration import API, FIXTURE_DIR, PRESENTATIONS, STARTS, day

ANALYTICS_LOGGER = "edustat.analytics"


# --- Фикстуры ----------------------------------------------------------------------------------

@pytest.fixture(scope="session")
def model_dir(tmp_path_factory):
    path = tmp_path_factory.mktemp("models")
    train_test_model(path)
    return path


@pytest.fixture
def lms(admin_client, db, monkeypatch, model_dir):
    """Контингент мини-набора, подмена коннектора и фоновой сессии, каталог моделей тестов."""
    import_contingent(db, FIXTURE_DIR, PRESENTATIONS, day(90))
    state = {"simulation_date": day(20)}
    app.dependency_overrides[get_connector] = lambda: OuladConnector(FIXTURE_DIR, PRESENTATIONS, STARTS)
    app.dependency_overrides[get_simulation_date] = lambda: state["simulation_date"]
    app.dependency_overrides[get_session_factory] = lambda: (lambda: nullcontext(db))
    monkeypatch.setattr(get_settings(), "model_dir", model_dir)
    return state


@pytest.fixture
def active_model(db, lms):
    return register_model_version(db, "catboost", "9.9", 0.85, activate=True)


def sync(admin_client, db, **body) -> SyncJob:
    response = admin_client.post(f"{API}/sync-jobs", json={"lms_source": "oulad", **body})
    assert response.status_code == 202, response.text
    db.expire_all()
    job = db.get(SyncJob, response.json()["sync_job_id"])
    assert job.status == SUCCESS
    return job


def student_id(db, lms_external_id: str) -> int:
    return db.scalar(text("SELECT student_id FROM academic.student WHERE lms_external_id = :e"),
                     {"e": lms_external_id})


def predictions(db) -> list[Prediction]:
    db.expire_all()
    return db.scalars(select(Prediction).order_by(Prediction.prediction_id)).all()


def pairs_in_scope(db) -> set[tuple[int, int]]:
    rows = db.execute(text("""SELECT DISTINCT s.student_id, ss.subject_id FROM academic.student s
                               JOIN academic.staff_subject ss USING (group_id)""")).all()
    return {tuple(r) for r in rows}


# --- FR-07: прогноз после каждой успешной синхронизации --------------------------------------------

def test_sync_creates_prediction_for_every_pair(admin_client, db, active_model):
    """FR-07: после успешной синхронизации у каждой пары «студент — дисциплина» есть прогноз."""
    sync(admin_client, db)

    rows = predictions(db)
    assert {(p.student_id, p.subject_id) for p in rows} == pairs_in_scope(db)
    assert len(rows) == 2
    assert all(0 <= p.risk_probability <= 1 for p in rows)


def test_incremental_sync_recalculates_only_affected_students(admin_client, db, lms, active_model):
    """FR-07, сценарий 1 (раздел 5.6.1): пересчёт только по студентам с новыми данными.
    День 21–26 приносит одно действие студента 1001 (день 25) — у 1002 прогноз не пересчитывается."""
    sync(admin_client, db)
    lms["simulation_date"] = day(26)
    sync(admin_client, db)

    by_student = {}
    for p in predictions(db):
        by_student[p.student_id] = by_student.get(p.student_id, 0) + 1
    assert by_student == {student_id(db, "1001"): 2, student_id(db, "1002"): 1}


def test_sync_without_new_records_does_not_recalculate(admin_client, db, active_model):
    """FR-07: повторная синхронизация без новых записей — пересчитывать нечего."""
    sync(admin_client, db)
    assert sync(admin_client, db).records_loaded == 0
    assert len(predictions(db)) == 2


# --- FR-08: уровни по порогам из конфига -----------------------------------------------------------

def test_risk_level_uses_thresholds_from_config(admin_client, db, active_model, monkeypatch):
    """FR-08: уровень прогноза — по порогам EDUSTAT_RISK_THRESHOLD_* (по умолчанию 0,30 / 0,40)."""
    sync(admin_client, db)
    defaults = Thresholds.from_settings()
    assert (defaults.medium, defaults.high) == (0.30, 0.40)
    for p in predictions(db):
        assert p.risk_level == risk_level(float(p.risk_probability), defaults)

    # Пороги меняются конфигом, без правки кода: при пороге HIGH 0,002 все пары — HIGH
    settings = get_settings()
    monkeypatch.setattr(settings, "risk_threshold_medium", 0.001)
    monkeypatch.setattr(settings, "risk_threshold_high", 0.002)
    assert admin_client.post(f"{API}/predictions/recalculate", json={}).status_code == 202
    latest = predictions(db)[-2:]
    assert [p.risk_level for p in latest] == ["HIGH", "HIGH"]


def test_cases_after_sync_and_recalculation(admin_client, db, active_model, monkeypatch):
    """FR-13, US-02: синхронизация создаёт случаи, ручной пересчёт обновляет их без повторной рассылки."""
    settings = get_settings()
    monkeypatch.setattr(settings, "risk_threshold_medium", 0.001)
    monkeypatch.setattr(settings, "risk_threshold_high", 0.002)
    sync(admin_client, db)
    cases = text("SELECT risk_case_id, prediction_id FROM analytics.risk_case ORDER BY risk_case_id")
    initial = dict(db.execute(cases).all())
    assert len(initial) == 2
    assert admin_client.post(f"{API}/predictions/recalculate", json={}).status_code == 202
    updated = dict(db.execute(cases).all())
    assert updated.keys() == initial.keys()
    assert set(updated.values()) == {p.prediction_id for p in predictions(db)[-2:]}
    assert set(updated.values()).isdisjoint(initial.values())
    assert db.scalar(text("SELECT count(*) FROM notification.notification WHERE type='RISK_DETECTED'")) == 2


def test_level_is_computed_from_rounded_probability():
    """FR-08: вероятность хранится с 3 знаками (NUMERIC(4,3)); уровень по ней же — 0,3996 → 0,400 HIGH."""
    t = Thresholds(medium=0.30, high=0.40)
    assert risk_level(round(0.3996, 3), t) == "HIGH"


# --- FR-09: три главных фактора через SHAP ---------------------------------------------------------

def test_each_prediction_has_three_factors_with_codes_and_units(admin_client, db, active_model):
    """FR-09: три фактора на прогноз — коды признаков (activity_drop_14d, …) и единицы RiskFactor.unit."""
    sync(admin_client, db)
    for p in predictions(db):
        factors = db.scalars(select(PredictionFactor).where(PredictionFactor.prediction_id == p.prediction_id)
                             .order_by(PredictionFactor.rank)).all()
        assert [f.rank for f in factors] == [1, 2, 3]
        assert len({f.factor for f in factors}) == 3
        for f in factors:
            assert f.factor in FEATURES
            assert f.unit == FEATURE_UNITS[f.factor]
            assert f.unit in {"ratio", "count", "percent", "hours"}


def test_factors_are_features_with_largest_shap(admin_client, db, active_model):
    """FR-09: факторы — признаки с наибольшим вкладом SHAP в прогноз, value — значение признака."""
    sync(admin_client, db)
    active = prediction.load_active_model(db)
    features = compute_features(load_feature_inputs(db, day(20)))
    _, shap = prediction.score(active, features)

    p = predictions(db)[0]
    i = list(features.index).index((p.student_id, p.subject_id))
    expected = prediction.top_factors(features.iloc[i][active.features], shap[i])
    stored = db.execute(select(PredictionFactor.factor, PredictionFactor.value, PredictionFactor.unit)
                        .where(PredictionFactor.prediction_id == p.prediction_id)
                        .order_by(PredictionFactor.rank)).all()
    assert [tuple(r) for r in stored] == expected


def test_top_factors_prefer_risk_raising_and_skip_missing_values():
    """FR-09: сначала признаки, повышающие риск (SHAP > 0), затем по модулю вклада;
    признак без значения (NaN) не показывается."""
    values = pd.Series({"activity_drop_14d": -0.62, "avg_score_pct": 91.0, "missed_assignments": 2.0,
                        "days_since_last_activity": math.nan, "actions_7d": 0.0})
    shap = np.array([0.4, -0.9, 0.7, 1.5, -0.1])

    factors = prediction.top_factors(values, shap)

    assert [f for f, _, _ in factors] == ["missed_assignments", "activity_drop_14d", "avg_score_pct"]
    assert (float(factors[1][1]), factors[1][2]) == (-0.62, "ratio")


# --- FR-10: история прогнозов с версией модели ------------------------------------------------------

def test_prediction_history_with_model_version(admin_client, dean_client, db, active_model, model_dir):
    """FR-10: пересчёт не перезаписывает прогноз, а добавляет новый; у каждого — своя версия модели."""
    sync(admin_client, db)
    shutil.copy(model_dir / "catboost-9.9.cbm", model_dir / "catboost-9.10.cbm")
    newer = register_model_version(db, "catboost", "9.10", 0.86, activate=True)
    assert admin_client.post(f"{API}/predictions/recalculate", json={}).status_code == 202

    rows = predictions(db)
    assert len(rows) == 4
    assert {p.model_version_id for p in rows} == {active_model.model_version_id, newer.model_version_id}

    sid = student_id(db, "1001")
    url = f"{API}/students/{sid}/predictions"
    history = dean_client.get(url, params={"only_last": "false"}).json()["items"]
    assert [p["model_version"] for p in history] == ["catboost-9.10", "catboost-9.9"]
    last = dean_client.get(f"{API}/students/{sid}/predictions").json()["items"]
    assert [p["prediction_id"] for p in last] == [history[0]["prediction_id"]]
    assert len(last[0]["top_factors"]) == 3


# --- Раздел 4.5: состояние «Ошибка расчёта» --------------------------------------------------------

def test_too_little_data_logs_reason(admin_client, dean_client, db, lms, active_model, caplog):
    """FR-07. Раздел 4.5, Рисунок 4.9: на 5-й день у курса ещё нет заданий со сроком — данных мало.
    Прогноз не сохраняется и не показывается, причина пишется в лог."""
    lms["simulation_date"] = day(5)
    caplog.set_level(logging.WARNING, logger=ANALYTICS_LOGGER)

    assert sync(admin_client, db).records_loaded > 0

    assert predictions(db) == []
    sid = student_id(db, "1001")
    assert dean_client.get(f"{API}/students/{sid}/predictions").json() == {"items": []}
    messages = [r.getMessage() for r in caplog.records if r.name == ANALYTICS_LOGGER]
    assert any("Ошибка расчёта" in m and prediction.NO_DUE_ASSESSMENTS in m for m in messages)


def test_course_without_activity_is_insufficient_but_inactive_student_is_not():
    """FR-07. Раздел 4.5: «мало данных» — курс без единого действия в LMS или без действий за 14 дней
    (курс закончился). Студент без действий в идущем курсе получает прогноз: это самый рискованный
    случай, а не нехватка данных."""
    # Дата расчёта — день 30. Курс 10 идёт (действие в день 25), студент 2 в нём не активен;
    # в курсе 20 действий нет вовсе; курс 30 закончился (последнее действие — день 16, 14 дней назад)
    data = inputs(activity=[(1, 10, 25, 5), (1, 30, 16, 3)],
                  plan=[(10, "a1", 10), (20, "b1", 10), (30, "c1", 10)],
                  pairs=[(1, 10), (2, 10), (1, 20), (1, 30)])
    as_of = data.pairs["as_of"].iloc[0].date()

    assert prediction.insufficient_subjects(data, as_of) == {20: prediction.NO_ACTIVITY,
                                                             30: prediction.COURSE_NOT_RUNNING}


def test_probability_out_of_range_is_not_saved(admin_client, db, active_model, monkeypatch, caplog):
    """FR-07. Раздел 4.5: вероятность вне [0; 1] (или NaN) не проходит проверку — прогноз не сохраняется."""
    real_score = prediction.score

    def broken_score(active, features):
        probability, shap = real_score(active, features)
        return np.array([1.5, math.nan])[: len(probability)], shap

    monkeypatch.setattr(prediction, "score", broken_score)
    caplog.set_level(logging.WARNING, logger=ANALYTICS_LOGGER)
    sync(admin_client, db)

    assert predictions(db) == []
    assert sum(prediction.BAD_PROBABILITY in r.getMessage() for r in caplog.records) == 2
    assert prediction.probability_is_valid(0.0) and prediction.probability_is_valid(1.0)


def test_without_active_model_sync_succeeds_and_error_is_logged(admin_client, db, lms, caplog):
    """FR-07, раздел 4.5: нет активной модели — синхронизация всё равно SUCCESS, прогнозов нет,
    причина в логе. Ошибка прогноза не откатывает загруженные данные."""
    caplog.set_level(logging.ERROR, logger=ANALYTICS_LOGGER)
    sync(admin_client, db)
    assert predictions(db) == []
    alert, = admin_client.get(f"{API}/notifications").json()["items"]
    assert alert["type"] == "PREDICTION_FAILED" and alert["link"] == "/admin"
    assert prediction.NO_MODEL in alert["body"] and "синхронизации №" in alert["body"]
    assert any("Ошибка расчёта" in r.getMessage() for r in caplog.records if r.name == ANALYTICS_LOGGER)


# --- API -----------------------------------------------------------------------------------------

def test_recalculate_returns_202_with_task_id_and_respects_scope(admin_client, db, active_model):
    """FR-07: POST /predictions/recalculate — 202 и task_id, расчёт в фоне; group_id и subject_id
    ограничивают область пересчёта."""
    sync(admin_client, db)
    group_id = db.scalar(text("SELECT group_id FROM academic.student WHERE lms_external_id = '1001'"))

    response = admin_client.post(f"{API}/predictions/recalculate", json={"group_id": group_id})
    assert response.status_code == 202
    uuid.UUID(response.json()["task_id"])
    assert len(predictions(db)) == 4

    other_group = db.scalar(text("SELECT max(group_id) + 1 FROM academic.study_group"))
    response = admin_client.post(f"{API}/predictions/recalculate", json={"group_id": other_group})
    assert response.status_code == 202
    assert len(predictions(db)) == 4


def test_prediction_notices(admin_client, dean_client, db, active_model, monkeypatch):
    """FR-07, FR-24: результат инициатору, частичные и полные ошибки активным администраторам."""
    from app.academic.models import Staff
    from app.auth.access import AppUser
    from app.notifications.models import Notice

    def administrator(login, active):
        staff = Staff(full_name="Тест", email=f"{login}@example.org", department="ИТ",
                      role="ADMIN", keycloak_user_id=uuid.uuid4())
        db.add(staff)
        db.flush()
        db.add(AppUser(staff_id=staff.staff_id, login=login, password_hash="!", is_active=active))
        db.flush()
        return staff.staff_id

    second = administrator("admin2", True)
    disabled = administrator("admin3", False)
    sync(admin_client, db)
    url = f"{API}/notifications"
    assert not admin_client.get(url).json()["items"]

    def run():
        response = admin_client.post(f"{API}/predictions/recalculate", json={})
        assert response.status_code == 202
        notices = admin_client.get(url).json()
        assert_matches(notices, response_schema("/notifications", "200"))
        notice = notices["items"][0]
        assert response.json()["task_id"] in notice["body"] and notice["link"] == "/admin"
        return notice

    success = run()
    assert success["type"] == "PREDICTION_COMPLETED" and "Сохранено прогнозов — 2" in success["body"]
    assert not db.scalars(select(Notice).filter_by(staff_id=second)).all()

    original = prediction.score

    def partial(active, features):
        scores, shap = original(active, features)
        scores[0] = math.nan
        return scores, shap

    monkeypatch.setattr(prediction, "score", partial)
    warning = run()
    assert warning["type"] == "PREDICTION_FAILED"
    assert "Сохранено прогнозов — 1. Ошибок — 1" in warning["body"]

    def broken(*args):
        raise RuntimeError("Внутренние данные")

    monkeypatch.setattr(prediction, "recalculate", broken)
    failed = run()
    assert failed["type"] == "PREDICTION_FAILED" and "Внутренние данные" not in failed["body"]
    assert len(admin_client.get(url).json()["items"]) == 3
    assert list(db.scalars(select(Notice.type).filter_by(staff_id=second))) == ["PREDICTION_FAILED"] * 2
    assert not db.scalars(select(Notice).filter_by(staff_id=disabled)).all()
    assert not dean_client.get(url).json()["items"]


def test_recalculate_rejects_invalid_body(admin_client, lms):
    """FR-07. Ошибка в теле запроса — 400 в формате RFC 7807 (как во всём API)."""
    response = admin_client.post(f"{API}/predictions/recalculate", json={"group_id": "abc"})
    assert response.status_code == 400
    assert response.headers["content-type"] == "application/problem+json"


def test_predictions_filter_by_subject_and_unknown_student(admin_client, dean_client, db, active_model):
    """FR-10: фильтр subject_id; несуществующий студент — 404."""
    sync(admin_client, db)
    sid = student_id(db, "1001")
    subject_id = predictions(db)[0].subject_id
    url = f"{API}/students/{sid}/predictions"
    items = dean_client.get(url, params={"subject_id": subject_id}).json()["items"]
    assert [p["subject_id"] for p in items] == [subject_id]
    unknown = dean_client.get(f"{API}/students/{sid}/predictions", params={"subject_id": 999999})
    assert unknown.json() == {"items": []}
    assert dean_client.get(f"{API}/students/999999/predictions").status_code == 404


def test_group_metrics(admin_client, dean_client, db, active_model):
    """FR-06, FR-08, FR-18: показатели группы — число студентов, средний балл
    и распределение по уровням по последнему прогнозу."""
    sync(admin_client, db)
    group_id = db.scalar(text("SELECT group_id FROM academic.student WHERE lms_external_id = '1001'"))
    body = dean_client.get(f"{API}/groups/{group_id}/metrics").json()

    students = db.scalar(text("SELECT count(*) FROM academic.student WHERE group_id = :g"), {"g": group_id})
    assert body["group_id"] == group_id and body["students_total"] == students

    features = compute_features(load_feature_inputs(db, day(20)))
    in_group = set(db.scalars(text("SELECT student_id FROM academic.student WHERE group_id = :g"),
                              {"g": group_id}))
    scores = features[features.index.get_level_values("student_id").isin(in_group)]["avg_score_pct"]
    assert body["avg_score_pct"] == pytest.approx(round(scores.mean(), 1))

    rows = [p for p in predictions(db) if p.student_id in in_group]
    expected = {level: sum(p.risk_level == level for p in rows) for level in ("LOW", "MEDIUM", "HIGH")}
    assert body["risk_distribution"] == expected
    assert "calculated_at" in body
    assert "avg_hours_in_lms_week" not in body   # часов в LMS нет в данных (deviations.md, п. 19)

    assert dean_client.get(f"{API}/groups/999999/metrics").status_code == 404


def test_group_metrics_without_predictions(dean_client, db, lms):
    """FR-18. Группа без прогнозов: распределение из нулей, даты расчёта нет."""
    group_id = db.scalar(text("SELECT min(group_id) FROM academic.study_group"))
    body = dean_client.get(f"{API}/groups/{group_id}/metrics").json()
    assert body["risk_distribution"] == {"LOW": 0, "MEDIUM": 0, "HIGH": 0}
    assert "calculated_at" not in body


# --- Контракт: ответы по схемам edustat-openapi.yaml -----------------------------------------------

def test_analytics_operations_match_spec():
    """FR-07, FR-10, FR-18. Пути, методы и operationId трёх методов этапа 4 совпадают со спецификацией."""
    ours = app.openapi()["paths"]
    for path, method, operation_id in [
            ("/students/{student_id}/predictions", "get", "listStudentPredictions"),
            ("/predictions/recalculate", "post", "recalculatePredictions"),
            ("/groups/{group_id}/metrics", "get", "getGroupMetrics")]:
        assert spec()["paths"][path][method]["operationId"] == operation_id
        assert ours[API + path][method]["operationId"] == operation_id
        assert "422" not in ours[API + path][method]["responses"]


def test_analytics_responses_match_spec(admin_client, dean_client, db, active_model):
    """FR-07, FR-10, FR-18. Проверка схем Prediction, GroupMetrics и ответа 202 при пересчёте."""
    sync(admin_client, db)
    sid = student_id(db, "1001")
    group_id = db.scalar(text("SELECT group_id FROM academic.student WHERE student_id = :s"), {"s": sid})

    for params in ({}, {"only_last": "false"}):
        body = dean_client.get(f"{API}/students/{sid}/predictions", params=params).json()
        assert body["items"]
        assert_matches(body, response_schema("/students/{student_id}/predictions", "200"))
    assert_matches(dean_client.get(f"{API}/groups/{group_id}/metrics").json(),
                   response_schema("/groups/{group_id}/metrics", "200"))

    recalc = _inline_refs(spec()["paths"]["/predictions/recalculate"]["post"]["responses"]["202"])
    OAS30Validator(recalc["content"]["application/json"]["schema"]).validate(
        admin_client.post(f"{API}/predictions/recalculate", json={}).json())

