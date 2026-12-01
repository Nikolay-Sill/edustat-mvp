"""Этап 3: метрики студента по дисциплине (FR-06), качество модели (NFR-16), реестр версий (NFR-17).

Синтетические данные в тестах признаков: курс начинается 2026-09-01 (день 0), дата расчёта —
день 30. Мини-набор tests/fixtures/oulad_mini — тот же, что в тестах этапа 2.
"""

from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.analytics.features import CUTOFF_DAYS, FEATURES, KEY, FeatureInputs, as_of_date, compute_features
from app.analytics.models import ModelVersion
from app.analytics.quality import evaluate, meets_nfr16, risk_level, roc_auc
from app.analytics.registry import ModelQualityError, register_model_version
from app.analytics.repository import load_feature_inputs
from app.analytics.training import OuladFrames, build_dataset, read_oulad_interim, to_feature_inputs
from app.core.db import get_session_factory
from app.integration.connectors.oulad import OuladConnector
from app.integration.router import get_connector, get_simulation_date
from app.main import app
from scripts.import_contingent import import_contingent
from tests.test_integration import API, FIXTURE_DIR, PRESENTATIONS, STARTS

START = date(2026, 9, 1)
AS_OF = 30


def d(n: int) -> pd.Timestamp:
    return pd.Timestamp(START + timedelta(days=n))


def inputs(activity=(), plan=(), results=(), pairs=((1, 10),)) -> FeatureInputs:
    """Таблицы FeatureInputs из кортежей; дни — номера дней курса."""
    return FeatureInputs(
        pairs=pd.DataFrame([(s, subj, d(AS_OF)) for s, subj in pairs], columns=KEY + ["as_of"]),
        activity=pd.DataFrame([(s, subj, d(n), c) for s, subj, n, c in activity],
                              columns=KEY + ["occurred_on", "action_count"]),
        plan=pd.DataFrame([(subj, a, d(n)) for subj, a, n in plan],
                          columns=["subject_id", "assessment_id", "due_on"]),
        results=pd.DataFrame([(s, subj, a, sc, 100, d(n)) for s, subj, a, sc, n in results],
                             columns=KEY + ["assessment_id", "score", "max_score", "submitted_on"]))


def row(features: pd.DataFrame, student=1, subject=10) -> pd.Series:
    return features.loc[(student, subject)]


# --- Признаки FR-06 ------------------------------------------------------------------------------

def test_activity_windows_7_and_14_days_and_drop():
    """FR-06: активность за 7 и 14 дней, активные дни и падение активности (пример FR-09)."""
    f = row(compute_features(inputs(activity=[
        (1, 10, 30, 2), (1, 10, 24, 3),    # последние 7 дней (дни 24–30): 5
        (1, 10, 23, 1), (1, 10, 17, 4),    # ещё в 14 днях (дни 17–30): 5 + 5 = 10
        (1, 10, 16, 10), (1, 10, 3, 15),   # предыдущие 14 дней (дни 3–16): 25
        (1, 10, 2, 100),                   # раньше обоих окон: только в actions_total
        (1, 10, 30, 1),                    # вторая строка того же дня (другой материал)
    ])))

    assert (f.actions_7d, f.actions_14d, f.active_days_14d) == (6, 11, 4)
    assert f.activity_drop_14d == pytest.approx((11 - 25) / 25)
    assert (f.actions_total, f.days_since_last_activity) == (136, 0)


def test_scores_and_submitted_share():
    """FR-06: средний балл в % от максимума и доля сданных заданий из тех, чей срок наступил."""
    f = row(compute_features(inputs(
        plan=[(10, "A1", 10), (10, "A2", 20), (10, "A3", 29), (10, "A4", 45)],  # A4 — срок после as_of
        results=[(1, 10, "A1", 80, 9), (1, 10, "A3", 50, 31),  # A3 сдана после as_of — ещё не сдана
                 (1, 10, "A4", 100, 25),                       # досрочно: в балл идёт, в долю — нет
                 (1, 10, None, 40, 12)])))                     # результат вне плана

    assert f.avg_score_pct == pytest.approx((80 + 100 + 40) / 3)
    assert f.submitted_share == pytest.approx(1 / 3) and f.missed_assignments == 2


def test_records_after_as_of_do_not_change_features():
    """FR-06, NFR-16: признаки не «заглядывают в будущее» — записи позже даты среза не влияют."""
    base = dict(activity=[(1, 10, 25, 3), (1, 10, 5, 7)], plan=[(10, "A1", 10)],
                results=[(1, 10, "A1", 70, 10)])
    future = dict(activity=base["activity"] + [(1, 10, 31, 50), (1, 10, 60, 50)],
                  plan=base["plan"] + [(10, "A2", 31)],
                  results=base["results"] + [(1, 10, "A2", 0, 31), (1, 10, None, 5, 40)])

    pd.testing.assert_frame_equal(compute_features(inputs(**base)), compute_features(inputs(**future)))


def test_pair_without_data_gets_zeros_and_missing_values():
    """FR-06: студент без следа в LMS остаётся в выборке; «нельзя посчитать» — NaN, а не 0."""
    f = compute_features(inputs(activity=[(2, 10, 20, 1)], pairs=[(1, 10), (2, 10)]))

    assert list(f.columns) == FEATURES and len(f) == 2
    empty = row(f)
    counts = (empty.actions_7d, empty.actions_14d, empty.actions_total, empty.missed_assignments)
    assert counts == (0, 0, 0, 0)
    assert np.isnan(empty.avg_score_pct) and np.isnan(empty.submitted_share)
    assert np.isnan(empty.days_since_last_activity) and empty.activity_drop_14d == 0


def test_cutoff_is_60th_course_day():
    """FR-06: дата среза — последний из первых 60 дней курса (день 59)."""
    assert CUTOFF_DAYS == 60 and as_of_date(START) == date(2026, 10, 30)


# --- Один код для обучения и сервиса -------------------------------------------------------------

@pytest.fixture
def synced(client, db):
    """Мини-набор загружен в БД синхронизацией этапа 2 целиком (дата симуляции — день 30)."""
    import_contingent(db, FIXTURE_DIR, PRESENTATIONS, date(2026, 11, 30))
    app.dependency_overrides[get_connector] = lambda: OuladConnector(FIXTURE_DIR, PRESENTATIONS, STARTS)
    app.dependency_overrides[get_simulation_date] = lambda: START + timedelta(days=30)
    app.dependency_overrides[get_session_factory] = lambda: (lambda: nullcontext(db))
    assert client.post(f"{API}/sync-jobs", json={"lms_source": "oulad"}).status_code == 202
    return db


@pytest.mark.parametrize("as_of_day", [9, 12, 20, 30])
def test_features_from_db_equal_features_from_oulad_csv(synced, as_of_day):
    """FR-06: признаки из БД (сервис) совпадают с признаками из CSV OULAD (ноутбук обучения).

    В мини-наборе есть отбракованные записи (неизвестный тип, пустой и неверный балл, чужой курс),
    экзамен без срока и записи «из будущего» — правила очистки в обоих путях должны совпасть."""
    db = synced
    from_db = compute_features(load_feature_inputs(db, START + timedelta(days=as_of_day)))
    ids = dict(db.execute(text("SELECT student_id, lms_external_id FROM academic.student")).all())
    subjects = dict(db.execute(text("SELECT subject_id, lms_course_id FROM academic.subject")).all())
    from_db.index = pd.MultiIndex.from_tuples(
        [(ids[s], subjects[subj]) for s, subj in from_db.index], names=KEY)

    from_csv = compute_features(to_feature_inputs(read_oulad_interim(FIXTURE_DIR), STARTS, as_of_day))
    from_csv = from_csv.loc[from_db.index]

    assert len(from_db) == 2
    pd.testing.assert_frame_equal(from_db.sort_index(), from_csv.sort_index())


def test_training_dataset_target_and_population():
    """FR-06, NFR-16: Fail/Withdrawn → 1; отчисленные до даты среза в выборку не входят."""
    frames = read_oulad_interim(FIXTURE_DIR)
    extra = pd.DataFrame([["DDD-2014J", "1004", "Withdrawn", "-5", "40"],    # отчислен до среза
                          ["DDD-2014J", "1005", "Withdrawn", "-5", "75"],    # отчислен после среза
                          ["DDD-2014J", "1006", "Distinction", "70", ""]],   # пришёл после среза
                         columns=["course", "id_student", "final_result", "date_registration",
                                  "date_unregistration"])
    students = pd.concat([frames.students[extra.columns], extra], ignore_index=True)
    data = build_dataset(OuladFrames(students, frames.assessments, frames.student_assessments,
                                     frames.vle_daily), STARTS)

    ddd = data.xs("DDD-2014J", level="subject_id")
    assert dict(ddd["target"]) == {"1001": 0, "1002": 1, "1005": 1}
    assert set(data.columns) >= set(FEATURES) | {"target", "module", "year"}


# --- Качество модели NFR-16 ----------------------------------------------------------------------

def test_risk_levels_follow_thresholds():
    """FR-08: LOW < 0,30 ≤ MEDIUM < 0,60 ≤ HIGH."""
    assert [risk_level(p) for p in (0.0, 0.299, 0.30, 0.599, 0.60, 1.0)] == [
        "LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH", "HIGH"]


def test_roc_auc_and_recall_high():
    """NFR-16: ROC-AUC через ранги (с учётом равных значений) и recall для HIGH при пороге 0,60."""
    y = [0, 0, 1, 1, 0, 1]
    p = [0.1, 0.4, 0.35, 0.8, 0.7, 0.7]
    # пары (позитив, негатив): 9 штук; выиграно 0.35>0.1; 0.8 > все 3; 0.7 > 0.1, 0.4 и ничья с 0.7
    assert roc_auc(y, p) == pytest.approx((1 + 3 + 2.5) / 9)

    m = evaluate(y, p)
    # evaluate округляет до 4 знаков — это отчётные числа
    assert m["recall_high"] == pytest.approx(2 / 3, abs=1e-4)
    assert m["precision_high"] == pytest.approx(2 / 3, abs=1e-4)
    shares = {"LOW": 1 / 6, "MEDIUM": 2 / 6, "HIGH": 3 / 6}
    assert m["level_share"] == {lvl: pytest.approx(v, abs=1e-4) for lvl, v in shares.items()}
    assert not meets_nfr16(m)
    assert meets_nfr16({"roc_auc": 0.80, "recall_high": 0.75})


# --- Реестр версий NFR-17 ------------------------------------------------------------------------

def test_model_below_080_cannot_be_activated(db):
    """NFR-17: версию с ROC-AUC ниже 0,80 нельзя активировать — ни функцией, ни напрямую в БД."""
    with pytest.raises(ModelQualityError):
        register_model_version(db, "catboost", "0.9", 0.7996, activate=True)  # не округляется до 0,800

    weak = register_model_version(db, "catboost", "0.9", 0.79)
    assert weak.is_active is False and weak.roc_auc == Decimal("0.790")
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE analytics.model_version SET is_active = true WHERE version = '0.9'"))
        db.flush()


def test_activation_keeps_single_active_version(db):
    """NFR-17, FR-10: активной остаётся одна версия; повторная регистрация не создаёт дубль."""
    first = register_model_version(db, "catboost", "1.0", 0.85, activate=True)
    second = register_model_version(db, "catboost", "1.1", 0.86, activate=True)
    again = register_model_version(db, "catboost", "1.1", 0.86, activate=True)

    db.expire_all()
    assert again.model_version_id == second.model_version_id
    active = db.scalars(ModelVersion.__table__.select().where(ModelVersion.is_active)).all()
    assert active == [second.model_version_id]
    assert db.get(ModelVersion, first.model_version_id).is_active is False
