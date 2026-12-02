"""Метрики студента по дисциплине (FR-06) — они же признаки модели прогноза.

Один и тот же код считает признаки и при обучении (ноутбук ml/notebooks/train.ipynb, данные OULAD),
и в сервисе (данные из БД, app/analytics/repository.py). Функция ничего не знает про источник:
на вход — четыре таблицы в общем формате (FeatureInputs), на выход — строка признаков на пару
«студент — дисциплина». Если бы обучение и сервис считали признаки по-разному, модель в сервисе
получала бы не те числа, на которых училась, и метрики качества из ноутбука ничего бы не значили.

Защита от «заглядывания в будущее»: у каждой пары своя дата расчёта as_of, и записи позже неё
отбрасываются здесь же, внутри функции, а не вызывающим кодом. Дата as_of включается: признаки
считаются «по состоянию на конец дня as_of».
"""

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

# Ключ пары. При обучении subject_id — код презентации OULAD ('DDD-2013J'), в сервисе — id дисциплины
KEY = ["student_id", "subject_id"]

# Дата среза: прогноз строится по первым 60 дням курса (дни 0–59), то есть за 1–2 месяца до сессии.
# Модель обучена именно в этой точке, поэтому и сервис должен прогнозировать в ней же
# (EDUSTAT_SIMULATION_DATE = 60-й день семестра, docs/deviations.md).
CUTOFF_DAYS = 60

# Имена признаков совпадают с RiskFactor.factor в API (FR-09).
# Базовый набор — метрики FR-06 (версия модели 1.0)
FEATURES_BASE = [
    "avg_score_pct",             # средний балл в % от максимума
    "submitted_share",           # доля сданных заданий из тех, чей срок наступил
    "missed_assignments",        # сколько заданий со сроком до as_of не сдано
    "actions_7d",                # активность за 7 дней (число действий в LMS)
    "actions_14d",               # активность за 14 дней
    "active_days_14d",           # сколько из последних 14 дней студент заходил в курс
    "activity_drop_14d",         # изменение активности: последние 14 дней к предыдущим 14
    "actions_total",             # активность с начала курса
    "days_since_last_activity",  # сколько дней назад было последнее действие
]
# Дополнительные признаки (этап 3, попытка поднять ROC-AUC до NFR-16). Брать ли их в модель,
# решается в ноутбуке только по данным 2013; состав признаков модели хранится в её отчёте
FEATURES_EXTRA = [
    "active_days_total",         # сколько дней с начала курса студент заходил в курс (регулярность)
    "avg_submit_delay_days",     # в среднем на сколько дней раньше (<0) или позже (>0) срока сдаёт работы
    "test_actions_total",        # действия в тестах и опросах (TEST_ATTEMPT)
    "forum_actions_total",       # действия на форумах и в вики (FORUM_POST)
]
# compute_features возвращает все признаки; модель берёт свой набор из отчёта
FEATURES = FEATURES_BASE + FEATURES_EXTRA

# Единицы для RiskFactor.unit в API: ratio, count, percent, hours
FEATURE_UNITS = {
    "avg_score_pct": "percent", "submitted_share": "ratio", "missed_assignments": "count",
    "actions_7d": "count", "actions_14d": "count", "active_days_14d": "count",
    "activity_drop_14d": "ratio", "actions_total": "count", "days_since_last_activity": "count",
    # Дни — count: в RiskFactor.unit нет единицы «дни», как и для days_since_last_activity
    "active_days_total": "count", "avg_submit_delay_days": "count",
    "test_actions_total": "count", "forum_actions_total": "count",
}


@dataclass(frozen=True)
class FeatureInputs:
    """Исходные данные для расчёта признаков. Даты — date или datetime64 (время отбрасывается).

    pairs:    student_id, subject_id, as_of — для каких пар и на какую дату считать
    activity: student_id, subject_id, occurred_on, activity_type, action_count — действия в LMS
              (строк на день может быть несколько: по материалам и типам). activity_type —
              одно из 5 значений спецификации: LOGIN, VIEW_MATERIAL, TEST_ATTEMPT, ...
    plan:     subject_id, assessment_id, due_on — задания плана контроля со сроком сдачи
    results:  student_id, subject_id, assessment_id, score, max_score, submitted_on — результаты
              контроля; assessment_id пустой, если задания нет в плане
    """

    pairs: pd.DataFrame
    activity: pd.DataFrame
    plan: pd.DataFrame
    results: pd.DataFrame


def as_of_date(course_start: date, cutoff_days: int = CUTOFF_DAYS) -> date:
    """Дата среза для курса: последний день из первых cutoff_days дней (день 0 — начало курса)."""
    return course_start + timedelta(days=cutoff_days - 1)


def _days(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series).dt.normalize().astype("datetime64[ns]")


def _id_text(series: pd.Series) -> pd.Series:
    """id задания → строка для сравнения: в БД это число, в OULAD — строка из CSV. Числа идут через
    Int64: столбец целых с пропуском pandas хранит как float, и id 5 превратился бы в «5.0»."""
    if pd.api.types.is_numeric_dtype(series):
        series = series.astype("Int64")
    return series.astype("string")


def _with_as_of(frame: pd.DataFrame, pairs: pd.DataFrame, on: list[str], when: str) -> pd.DataFrame:
    """Присоединяет as_of пары и оставляет только записи не позже неё; ago — сколько дней назад."""
    merged = frame.merge(pairs, on=on, how="inner")
    merged["ago"] = (merged["as_of"] - _days(merged[when])).dt.days
    return merged[merged["ago"] >= 0]


def compute_features(inputs: FeatureInputs) -> pd.DataFrame:
    """Признаки по каждой паре из inputs.pairs. Индекс — (student_id, subject_id), столбцы — FEATURES.

    Пропуск (NaN) означает «посчитать нельзя»: нет ни одной оценки, ни одного задания со сроком,
    ни одного действия. CatBoost обрабатывает пропуски сам, и это честнее, чем подставлять 0:
    «нет оценок» и «оценка 0 %» — разные ситуации.
    """
    pairs = inputs.pairs[KEY + ["as_of"]].drop_duplicates(KEY).copy()
    pairs["as_of"] = _days(pairs["as_of"])
    index = pd.MultiIndex.from_frame(pairs[KEY])
    out = pd.DataFrame(index=index)

    # --- Активность в LMS ---
    act = _with_as_of(inputs.activity[KEY + ["occurred_on", "activity_type", "action_count"]],
                      pairs, KEY, "occurred_on")
    act["action_count"] = act["action_count"].astype(float)

    def actions(first_ago: int, last_ago: int) -> pd.Series:
        window = act[act["ago"].between(first_ago, last_ago)]
        return window.groupby(KEY)["action_count"].sum().reindex(index, fill_value=0.0)

    out["actions_7d"] = actions(0, 6)
    out["actions_14d"] = actions(0, 13)
    previous_14d = actions(14, 27)
    out["active_days_14d"] = (act[act["ago"] <= 13].groupby(KEY)["ago"].nunique()
                              .reindex(index, fill_value=0).astype(float))
    # Падение активности: -0,62 = «на 62 % меньше, чем две недели до этого» (пример из FR-09).
    # Если раньше активности не было: 0, когда её нет и сейчас, иначе рост не определён — NaN
    out["activity_drop_14d"] = np.where(
        previous_14d > 0, (out["actions_14d"] - previous_14d) / previous_14d.where(previous_14d > 0),
        np.where(out["actions_14d"] > 0, np.nan, 0.0))
    out["actions_total"] = act.groupby(KEY)["action_count"].sum().reindex(index, fill_value=0.0)
    out["days_since_last_activity"] = act.groupby(KEY)["ago"].min().reindex(index).astype(float)
    out["active_days_total"] = act.groupby(KEY)["ago"].nunique().reindex(index, fill_value=0).astype(float)
    by_type = {"test_actions_total": "TEST_ATTEMPT", "forum_actions_total": "FORUM_POST"}
    for feature, activity_type in by_type.items():
        out[feature] = (act[act["activity_type"] == activity_type].groupby(KEY)["action_count"].sum()
                        .reindex(index, fill_value=0.0))

    # --- Результаты контроля ---
    res = _with_as_of(inputs.results[KEY + ["assessment_id", "score", "max_score", "submitted_on"]],
                      pairs, KEY, "submitted_on")
    pct = res["score"].astype(float) / res["max_score"].astype(float) * 100
    out["avg_score_pct"] = pct.groupby([res["student_id"], res["subject_id"]]).mean().reindex(index)

    # --- Доля сданных заданий: из заданий со сроком до as_of — сколько сдано к as_of ---
    plan = inputs.plan[["subject_id", "assessment_id", "due_on"]].assign(
        assessment_id=lambda df: _id_text(df["assessment_id"]))
    due = _with_as_of(plan, pairs, ["subject_id"], "due_on")
    submitted = res.loc[res["assessment_id"].notna(), KEY + ["assessment_id"]]
    submitted = submitted.assign(assessment_id=_id_text(submitted["assessment_id"])).drop_duplicates()
    submitted["done"] = 1.0
    due = due[KEY + ["assessment_id"]].merge(submitted, on=KEY + ["assessment_id"], how="left")
    due["done"] = due["done"].fillna(0.0)
    by_pair = due.groupby(KEY)["done"]
    n_due = by_pair.size().reindex(index, fill_value=0)
    n_done = by_pair.sum().reindex(index, fill_value=0.0)
    out["submitted_share"] = (n_done / n_due).where(n_due > 0)
    out["missed_assignments"] = (n_due - n_done).astype(float)

    # --- Своевременность: сдача относительно срока по всем сданным к as_of заданиям плана.
    # Срок будущего задания известен заранее (план публикуется в начале курса), поэтому досрочная
    # сдача задания со сроком после as_of — не утечка
    timely = res.loc[res["assessment_id"].notna(), KEY + ["assessment_id", "submitted_on"]]
    timely = timely.assign(assessment_id=_id_text(timely["assessment_id"])).merge(
        plan, on=["subject_id", "assessment_id"])
    delay = (_days(timely["submitted_on"]) - _days(timely["due_on"])).dt.days.astype(float)
    out["avg_submit_delay_days"] = (delay.groupby([timely["student_id"], timely["subject_id"]]).mean()
                                    .reindex(index))

    return out[FEATURES].astype(float)
