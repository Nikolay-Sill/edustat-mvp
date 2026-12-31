"""Расчёт прогноза по парам «студент — дисциплина»: вероятность, уровень, три фактора (FR-07 – FR-10).

Как считается один пересчёт:
1. Берутся пары из области пересчёта (Scope): все, дисциплина, группа или пары, затронутые
   синхронизацией. Признаки FR-06 считает тот же compute_features, что и при обучении модели.
2. Проверка «хватает ли данных» по каждой дисциплине. Если нет — состояние «Ошибка расчёта»
   (раздел 4.5 документации, Рисунок 4.9): прогноз не сохраняется, причина пишется в лог.
3. Активная модель из analytics.model_version даёт вероятность, значения SHAP — вклад каждого
   признака. Вероятность вне [0; 1] — тоже «Ошибка расчёта».
4. Уровень риска — по порогам из конфига (FR-08). Прогноз и три фактора записываются новой строкой:
   старые прогнозы не меняются, так хранится история с версией модели (FR-10).
"""

import logging
import math
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, Pool
from sqlalchemy import insert, select, text
from sqlalchemy.orm import Session

from app.academic.models import StudyGroup, Subject
from app.analytics.features import FEATURE_UNITS, KEY, FeatureInputs, compute_features
from app.analytics.models import ModelVersion, Prediction, PredictionFactor
from app.analytics.quality import Thresholds, risk_level
from app.analytics.repository import load_feature_inputs
from app.core.config import get_settings
from app.core.db import SessionFactory
from app.notifications.admin import notify_admins
from app.risk_cases.service import apply_predictions

logger = logging.getLogger("edustat.analytics")

TOP_FACTORS = 3
# Курс считается идущим, если за это окно (как actions_14d) по нему было хоть одно действие в LMS
RUNNING_WINDOW_DAYS = 14
# prediction_factor.value — NUMERIC(8,3): больше по модулю в столбец не помещается
_MAX_FACTOR_VALUE = Decimal("99999.999")
_THOUSANDTH = Decimal("0.001")

# Причины состояния «Ошибка расчёта» — они же ключи в RecalcResult.failed и текст в логе
NO_ACTIVITY = "в LMS нет ни одного действия по дисциплине на дату расчёта"
COURSE_NOT_RUNNING = "за 14 дней до даты расчёта по дисциплине нет ни одного действия в LMS — курс не идёт"
NO_DUE_ASSESSMENTS = "в плане контроля нет ни одного задания со сроком до даты расчёта"
BAD_PROBABILITY = "вероятность вне диапазона [0; 1]"
NO_MODEL = "нет активной версии модели или её файла"


class ModelUnavailableError(RuntimeError):
    """Нет активной версии модели или её файла в EDUSTAT_MODEL_DIR."""


@dataclass(frozen=True)
class ActiveModel:
    model_version_id: int
    name: str                   # catboost-1.1 — так версия показывается в API (Prediction.model_version)
    model: CatBoostClassifier
    features: list[str]         # порядок признаков, на котором обучена модель


@dataclass(frozen=True)
class Scope:
    """Какие пары пересчитывать. Пустые поля — без ограничения; pairs — явный список пар."""

    group_id: int | None = None
    subject_id: int | None = None
    pairs: frozenset[tuple[int, int]] | None = None

    def describe(self) -> str:
        if self.pairs is not None:
            return f"пары после синхронизации ({len(self.pairs)})"
        parts = [f"{name}={value}" for name, value in (("group_id", self.group_id),
                                                         ("subject_id", self.subject_id)) if value]
        return ", ".join(parts) or "все пары"


@dataclass
class RecalcResult:
    saved: int = 0
    failed: Counter = field(default_factory=Counter)   # причина → число пар без прогноза


# --- Модель ------------------------------------------------------------------------------------

@lru_cache(maxsize=4)
def _read_model(path: Path, mtime: float) -> CatBoostClassifier:
    """Файл модели читается один раз; mtime в ключе кэша — чтобы подхватить перезаписанный файл."""
    model = CatBoostClassifier()
    model.load_model(str(path))
    return model


def load_active_model(session: Session, model_dir: Path | None = None) -> ActiveModel:
    version = session.scalars(select(ModelVersion).where(ModelVersion.is_active)).first()
    if version is None:
        raise ModelUnavailableError("в analytics.model_version нет активной версии "
                                    "(python -m scripts.register_model --activate)")
    name = f"{version.algorithm}-{version.version}"
    path = (model_dir or get_settings().model_dir) / f"{name}.cbm"
    if not path.exists():
        raise ModelUnavailableError(f"активна версия {name}, но нет файла {path}")
    model = _read_model(path, path.stat().st_mtime)
    return ActiveModel(version.model_version_id, name, model, list(model.feature_names_))


def score(active: ActiveModel, features: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Вероятность задолженности и значения SHAP (строка — пара, столбец — признак).

    SHAP считает сам CatBoost (ShapValues) — пакет shap для этого не нужен. Значение SHAP — вклад
    признака в логит прогноза: > 0 — признак повышает риск, < 0 — снижает. Последний столбец
    ответа CatBoost — базовое значение модели, он отбрасывается."""
    x = features[active.features]
    probability = active.model.predict_proba(x)[:, 1]
    shap = active.model.get_feature_importance(Pool(x), type="ShapValues")[:, :-1]
    return probability, shap


# --- Проверки «Ошибки расчёта» -------------------------------------------------------------------

def insufficient_subjects(inputs: FeatureInputs, as_of: date) -> dict[int, str]:
    """Дисциплины, по которым данных для прогноза мало (раздел 4.5, риск «преподаватели ведут курсы
    по-разному» из раздела 7). Критерий — уровень курса, а не студента: студент без единого действия
    в работающем курсе — не «мало данных», а как раз самый рискованный случай, его прогноз нужен.
    Дисциплина без данных — значит, курс в LMS не ведётся, и прогноз по нему был бы выдумкой.
    Курс, по которому за 14 дней никто ничего не сделал, уже закончился (или ещё не начался): у всех
    его студентов «активность упала до нуля», и модель отправила бы в HIGH всю дисциплину."""
    until = pd.Timestamp(as_of)
    occurred = pd.to_datetime(inputs.activity["occurred_on"])
    last_action = inputs.activity.loc[occurred <= until].assign(on=occurred).groupby("subject_id")["on"].max()
    with_due = set(inputs.plan.loc[pd.to_datetime(inputs.plan["due_on"]) <= until, "subject_id"])
    reasons = {}
    for subject_id in inputs.pairs["subject_id"].unique():
        if subject_id not in last_action.index:
            reasons[subject_id] = NO_ACTIVITY
        elif (until - last_action[subject_id]).days >= RUNNING_WINDOW_DAYS:
            reasons[subject_id] = COURSE_NOT_RUNNING
        elif subject_id not in with_due:
            reasons[subject_id] = NO_DUE_ASSESSMENTS
    return reasons


def probability_is_valid(probability: float) -> bool:
    return not math.isnan(probability) and 0.0 <= probability <= 1.0


# --- Факторы -----------------------------------------------------------------------------------

def top_factors(values: pd.Series, shap: np.ndarray, k: int = TOP_FACTORS) -> list[tuple[str, Decimal, str]]:
    """Три признака, сильнее всего повлиявшие на прогноз (FR-09): (код, значение, единица).

    Сначала — признаки, которые повышают риск (SHAP > 0), по убыванию вклада: преподавателю нужно
    видеть причины риска, а не «высокий средний балл». Если таких меньше трёх, добираем по модулю
    вклада. Признак без значения (NaN — «посчитать нельзя») пропускается: число показать нечем.
    В value — значение самого признака (activity_drop_14d = -0.62), а не SHAP: его понимает человек."""
    names = list(values.index)
    raising = sorted((i for i in range(len(names)) if shap[i] > 0), key=lambda i: -shap[i])
    others = sorted((i for i in range(len(names)) if shap[i] <= 0), key=lambda i: -abs(shap[i]))
    order = raising + others
    factors = []
    for i in order:
        value = values.iloc[i]
        if pd.isna(value):
            continue
        rounded = Decimal(str(value)).quantize(_THOUSANDTH, ROUND_HALF_UP)
        if abs(rounded) > _MAX_FACTOR_VALUE:
            continue
        factors.append((names[i], rounded, FEATURE_UNITS.get(names[i])))
        if len(factors) == k:
            break
    return factors


# --- Пересчёт ----------------------------------------------------------------------------------

def _subjects_in_scope(session: Session, scope: Scope) -> list[int] | None:
    if scope.subject_id is not None:
        return [scope.subject_id]
    if scope.pairs is not None:
        return sorted({subject for _, subject in scope.pairs})
    if scope.group_id is not None:
        return list(session.scalars(text(
            "SELECT DISTINCT subject_id FROM academic.staff_subject WHERE group_id = :g ORDER BY 1"),
            {"g": scope.group_id}))
    return None


def _pairs_in_scope(session: Session, pairs: pd.DataFrame, scope: Scope) -> pd.DataFrame:
    if scope.group_id is not None:
        students = set(session.scalars(text("SELECT student_id FROM academic.student WHERE group_id = :g"),
                                       {"g": scope.group_id}))
        pairs = pairs[pairs["student_id"].isin(students)]
    if scope.pairs is not None:
        keys = pd.MultiIndex.from_frame(pairs[KEY])
        pairs = pairs[keys.isin(list(scope.pairs))]
    return pairs


def recalculate(session: Session, as_of: date, scope: Scope = Scope(),
                model_dir: Path | None = None, thresholds: Thresholds | None = None) -> RecalcResult:
    """Пересчитывает прогнозы пар из scope на дату as_of и фиксирует их (commit)."""
    result = RecalcResult()
    subjects = _subjects_in_scope(session, scope)
    if subjects == []:
        return result
    inputs = load_feature_inputs(session, as_of, subjects)
    pairs = _pairs_in_scope(session, inputs.pairs, scope)
    if pairs.empty:
        return result

    # «Ошибка расчёта» по дисциплине: мало данных — пары без прогноза, причина в лог
    for subject_id, reason in insufficient_subjects(inputs, as_of).items():
        n = int((pairs["subject_id"] == subject_id).sum())
        if n:
            logger.warning("Ошибка расчёта: subject_id=%s, пар %s, дата %s — прогноз не сохранён: %s",
                           subject_id, n, as_of, reason)
            result.failed[reason] += n
            pairs = pairs[pairs["subject_id"] != subject_id]
    if pairs.empty:
        return result

    try:
        active = load_active_model(session, model_dir)
    except ModelUnavailableError as exc:
        logger.error("Ошибка расчёта: %s пар без прогноза — %s", len(pairs), exc)
        result.failed[NO_MODEL] += len(pairs)
        return result

    features = compute_features(FeatureInputs(pairs, inputs.activity, inputs.plan, inputs.results))
    probabilities, shap = score(active, features)
    thresholds = thresholds or Thresholds.from_settings()

    rows, factor_rows = [], []
    for i, (student_id, subject_id) in enumerate(features.index):
        p = float(probabilities[i])
        if not probability_is_valid(p):
            logger.warning("Ошибка расчёта: student_id=%s, subject_id=%s — прогноз не сохранён: %s (%s)",
                           student_id, subject_id, BAD_PROBABILITY, p)
            result.failed[BAD_PROBABILITY] += 1
            continue
        # Уровень — по уже округлённой вероятности, чтобы в ответе не было «0.400 MEDIUM»
        rounded = Decimal(str(p)).quantize(_THOUSANDTH, ROUND_HALF_UP)
        rows.append({"student_id": int(student_id), "subject_id": int(subject_id),
                     "model_version_id": active.model_version_id, "risk_probability": rounded,
                     "risk_level": risk_level(float(rounded), thresholds)})
        factor_rows.append(top_factors(features.iloc[i][active.features], shap[i]))

    if rows:
        # Сериализуем запись пакетных пересчётов, включая пары без открытого случая.
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext('edustat.predictions'))"))
        ids = session.scalars(insert(Prediction).returning(Prediction.prediction_id,
                                                           sort_by_parameter_order=True), rows).all()
        factors = [{"prediction_id": pid, "rank": rank, "factor": f, "value": v, "unit": u}
                   for pid, top in zip(ids, factor_rows, strict=True)
                   for rank, (f, v, u) in enumerate(top, start=1)]
        if factors:
            session.execute(insert(PredictionFactor), factors)
        apply_predictions(session, ids)
    session.commit()
    result.saved = len(rows)
    return result


def affected_scope(session: Session, sync_job_id: int) -> Scope:
    """Пары, затронутые синхронизацией (сценарий 1, раздел 5.6.1): у студента появились новые действия
    или результаты. Если по дисциплине пришёл план контроля, меняется доля сданных у всех её студентов —
    пересчитываются все пары дисциплины."""
    rows = session.execute(text("""
        SELECT student_id, subject_id FROM integration.activity WHERE sync_job_id = :job
        UNION
        SELECT student_id, subject_id FROM integration.exam_result WHERE sync_job_id = :job
        UNION
        SELECT s.student_id, ss.subject_id
          FROM integration.assessment a
          JOIN academic.staff_subject ss ON ss.subject_id = a.subject_id
          JOIN academic.student s ON s.group_id = ss.group_id
         WHERE a.sync_job_id = :job"""), {"job": sync_job_id}).all()
    return Scope(pairs=frozenset((int(s), int(subj)) for s, subj in rows))


def log_result(label: str, result: RecalcResult) -> None:
    failed = ", ".join(f"{reason}: {n}" for reason, n in result.failed.items()) or "нет"
    logger.info("%s: сохранено прогнозов %s; без прогноза (ошибка расчёта) — %s", label, result.saved, failed)


def report_result(session: Session, label: str, result: RecalcResult | None,
                  initiator: int | None = None) -> None:
    """FR-07. Одна сводка на запуск, включая частичный сбой. Авторасчёт сообщает только об ошибках."""
    if result is None:
        detail = "Сбой расчёта. Подробности в журнале сервера."
    else:
        log_result(label, result)
        detail = f"Сохранено прогнозов — {result.saved}. Ошибок — {sum(result.failed.values())}."
        if result.failed:
            detail += " Причины — " + ", ".join(f"{reason} ({n})" for reason, n in result.failed.items())
        elif not result.saved:
            detail += " Для выбранных фильтров нет студентов с назначенными дисциплинами."
    if result is None or result.failed:
        notify_admins(session, "PREDICTION_FAILED", "Ошибка расчёта прогнозов",
                      f"{label}. {detail}", "/admin")
    elif initiator is not None:
        notify_admins(session, "PREDICTION_COMPLETED", "Пересчёт прогнозов завершён",
                      f"{label}. {detail}", "/admin", initiator)
    session.commit()


def run_recalculation(session_factory: SessionFactory, task_id: uuid.UUID, scope: Scope, as_of: date,
                      initiator: int) -> None:
    """Фоновая задача POST /predictions/recalculate."""
    with session_factory() as session:
        label = f"Пересчёт {task_id}"
        try:
            group = session.get(StudyGroup, scope.group_id) if scope.group_id is not None else None
            subject = session.get(Subject, scope.subject_id) if scope.subject_id is not None else None
            group_name = group.group_name if group else (
                f"Группа №{scope.group_id}" if scope.group_id is not None else "Все группы")
            subject_name = subject.subject_name if subject else (
                f"Дисциплина №{scope.subject_id}" if scope.subject_id is not None else "Все дисциплины")
            label += f" · {group_name} · {subject_name}"
            result = recalculate(session, as_of, scope)
        except Exception:
            session.rollback()
            logger.exception("Пересчёт %s (%s) завершился ошибкой", task_id, scope.describe())
            result = None
        report_result(session, label, result, initiator)
