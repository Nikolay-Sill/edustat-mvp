"""Обучающая выборка из OULAD: те же признаки FR-06, что в сервисе, плюс целевая переменная.

Данные читаются напрямую из CSV (data/raw/archive — все модули, а не только подмножество из БД)
и приводятся к тем же правилам, что и при загрузке в БД (app/integration/mapping.py):
- активность — клики VLE с известным типом материала + событие «сдана работа» на каждую сдачу;
- результаты — оценки с баллом 0–100 и известным видом контроля, остальные отбраковываются;
- план контроля — задания с известным сроком.
Что оба пути действительно дают одинаковые признаки, проверяет tests/test_analytics.py
(мини-набор: признаки из CSV == признаки из БД после синхронизации).

Целевая переменная: final_result = Fail или Withdrawn → 1 («задолженность»), Pass/Distinction → 0.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from app.analytics.features import CUTOFF_DAYS, KEY, FeatureInputs, compute_features
from app.integration.connectors.oulad import SUBMISSION_TYPE
from app.integration.mapping import ACTIVITY_TYPES, EXAM_TYPES, MAX_SCORE

POSITIVE_RESULTS = {"Fail", "Withdrawn"}


@dataclass(frozen=True)
class OuladFrames:
    """Таблицы OULAD в формате data/interim (см. scripts/prepare_oulad.py). Курс — 'DDD-2013J'."""

    # course, id_student, final_result, date_registration, date_unregistration
    students: pd.DataFrame
    assessments: pd.DataFrame          # course, id_assessment, assessment_type, date, weight
    student_assessments: pd.DataFrame  # course, id_assessment, id_student, date_submitted, score
    vle_daily: pd.DataFrame            # course, date, id_student, activity_type, sum_click


def _course(df: pd.DataFrame) -> pd.Series:
    return df["code_module"] + "-" + df["code_presentation"]


def read_oulad_raw(raw_dir: Path, presentations: list[str] | None = None) -> OuladFrames:
    """Сырые CSV OULAD → OuladFrames. Клики сразу суммируются по «студент × день × тип материала»:
    для признаков материал не важен, а 10,6 млн строк studentVle сворачиваются в несколько раз."""
    def read(name: str, **kwargs) -> pd.DataFrame:
        df = pd.read_csv(raw_dir / name, dtype=str, keep_default_na=False, **kwargs)
        df["course"] = _course(df)
        return df if presentations is None else df[df["course"].isin(presentations)]

    info = read("studentInfo.csv")
    registration = read("studentRegistration.csv")
    students = info.merge(registration[["course", "id_student", "date_registration", "date_unregistration"]],
                          on=["course", "id_student"])
    assessments = read("assessments.csv")
    sa = pd.read_csv(raw_dir / "studentAssessment.csv", dtype=str, keep_default_na=False)
    sa = sa.merge(assessments[["id_assessment", "course"]], on="id_assessment")

    vle_types = read("vle.csv")[["id_site", "activity_type"]].drop_duplicates("id_site")
    clicks = pd.read_csv(raw_dir / "studentVle.csv", dtype={
        "code_module": "category", "code_presentation": "category", "id_student": "int64",
        "id_site": "int64", "date": "int32", "sum_click": "int64"})
    clicks["course"] = (clicks["code_module"].astype(str) + "-" + clicks["code_presentation"].astype(str))
    if presentations is not None:
        clicks = clicks[clicks["course"].isin(presentations)]
    clicks = clicks.merge(vle_types.astype({"id_site": "int64"}), on="id_site", how="left")
    clicks["activity_type"] = clicks["activity_type"].fillna("")
    vle_daily = (clicks.groupby(["course", "date", "id_student", "activity_type"], as_index=False)
                 ["sum_click"].sum().astype({"id_student": str}))

    return OuladFrames(
        students=students[["course", "id_student", "final_result",
                           "date_registration", "date_unregistration"]],
        assessments=assessments[["course", "id_assessment", "assessment_type", "date", "weight"]],
        student_assessments=sa[["course", "id_assessment", "id_student", "date_submitted", "score"]],
        vle_daily=vle_daily)


def read_oulad_interim(interim_dir: Path) -> OuladFrames:
    """Подготовленный набор data/interim (или мини-набор тестов) → OuladFrames."""
    def read(name: str) -> pd.DataFrame:
        return pd.read_csv(interim_dir / name, dtype=str, keep_default_na=False)

    vle = read("vle_daily.csv").astype({"date": int, "sum_click": int})
    return OuladFrames(read("students.csv"), read("assessments.csv"), read("student_assessments.csv"), vle)


def to_feature_inputs(frames: OuladFrames, presentation_start: dict[str, date],
                      as_of_day: int = CUTOFF_DAYS - 1) -> FeatureInputs:
    """OuladFrames → FeatureInputs по правилам загрузки в БД. День курса → дата, как в мок-коннекторе:
    начало презентации + номер дня. as_of — день as_of_day каждого курса (по умолчанию 59-й,
    т. е. первые 60 дней)."""
    def start(course: pd.Series) -> pd.Series:
        return pd.to_datetime(course.str.split("-", n=1).str[1].map(presentation_start))

    def to_date(course: pd.Series, day: pd.Series) -> pd.Series:
        return start(course) + pd.to_timedelta(pd.to_numeric(day), unit="D")

    def rename(df: pd.DataFrame) -> pd.DataFrame:
        return df.rename(columns={"id_student": "student_id", "course": "subject_id"})

    pairs = rename(frames.students[["id_student", "course"]].drop_duplicates())
    pairs["as_of"] = start(pairs["subject_id"]) + timedelta(days=as_of_day)

    # Клики VLE: тип материала должен быть известен (иначе в БД — UNKNOWN_ACTIVITY_TYPE)
    vle = frames.vle_daily[frames.vle_daily["activity_type"].isin(ACTIVITY_TYPES)]
    vle = rename(vle.assign(occurred_on=to_date(vle["course"], vle["date"]), action_count=vle["sum_click"],
                            activity_type=vle["activity_type"].map(ACTIVITY_TYPES)))
    # Сдача работы — отдельное действие ASSIGNMENT_SUBMIT, даже если балл потом отбракован
    sa = frames.student_assessments
    submits = rename(sa.assign(occurred_on=to_date(sa["course"], sa["date_submitted"]), action_count=1,
                               activity_type=ACTIVITY_TYPES[SUBMISSION_TYPE]))
    columns = KEY + ["occurred_on", "activity_type", "action_count"]
    activity = pd.concat([vle[columns], submits[columns]], ignore_index=True)

    a = frames.assessments
    a = a[a["assessment_type"].isin(EXAM_TYPES)]
    planned = a[a["date"].str.strip() != ""]
    weight = pd.to_numeric(planned["weight"].replace("", "0"), errors="coerce")
    planned = planned[weight.between(0, float(MAX_SCORE))]
    plan = rename(planned.assign(due_on=to_date(planned["course"], planned["date"]),
                                 assessment_id=planned["id_assessment"]))
    plan = plan[["subject_id", "assessment_id", "due_on"]]

    # Результаты: вид контроля известен, балл — число 0–100 (иначе MISSING_SCORE / INVALID_SCORE)
    res = sa[sa["id_assessment"].isin(a["id_assessment"])].copy()
    res["score"] = pd.to_numeric(res["score"], errors="coerce")
    res = res[res["score"].between(0, float(MAX_SCORE))]
    res = rename(res.assign(
        max_score=float(MAX_SCORE), submitted_on=to_date(res["course"], res["date_submitted"]),
        # Как LEFT JOIN с планом в БД: у результата без задания в плане assessment_id пустой
        assessment_id=res["id_assessment"].where(res["id_assessment"].isin(planned["id_assessment"]))))
    results = res[KEY + ["assessment_id", "score", "max_score", "submitted_on"]]
    return FeatureInputs(pairs=pairs, activity=activity, plan=plan, results=results)


def build_dataset(frames: OuladFrames, presentation_start: dict[str, date],
                  cutoff_days: int = CUTOFF_DAYS) -> pd.DataFrame:
    """Выборка для обучения: признаки на дату среза + target + курс, модуль, год.

    Из выборки исключаются студенты, которые к дате среза уже отчислились (date_unregistration
    не позже дня среза) или ещё не зарегистрировались: их исход известен заранее (или студента
    ещё нет), прогноз для них не нужен, а оставить их — значит подсказать модели ответ.
    """
    as_of_day = cutoff_days - 1
    students = frames.students.copy()
    unregistered = pd.to_numeric(students["date_unregistration"], errors="coerce")
    registered = pd.to_numeric(students["date_registration"], errors="coerce")
    active = ~(unregistered <= as_of_day) & ~(registered > as_of_day)
    students = students[active]

    population = OuladFrames(students, frames.assessments, frames.student_assessments, frames.vle_daily)
    features = compute_features(to_feature_inputs(population, presentation_start, as_of_day))

    labels = students.rename(columns={"id_student": "student_id", "course": "subject_id"}).set_index(KEY)
    data = features.join(labels[["final_result"]])
    data["target"] = data["final_result"].isin(POSITIVE_RESULTS).astype(int)
    course = data.index.get_level_values("subject_id").to_series(index=data.index)
    data["module"] = course.str.split("-").str[0]
    data["presentation"] = course.str.split("-").str[1]
    data["year"] = data["presentation"].str[:4].astype(int)
    return data
