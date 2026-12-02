"""Мок-коннектор LMS на подготовленном подмножестве OULAD (data/interim, см. scripts/prepare_oulad.py).

Изображает API LMS, которая отдаёт события за период. Данные OULAD исторические, поэтому:
- день курса переводится в реальную дату: начало презентации из конфига + номер дня;
- «сегодня» для LMS — дата симуляции: сервис передаёт её как верхнюю границу until,
  и записи из «будущего» не отдаются. Сдвигая дату симуляции, получаем инкрементальную загрузку;
- исключение — план контроля (задания и сроки сдачи, V4): курс публикует его в начале семестра,
  поэтому он отдаётся целиком при каждой синхронизации, а дубли отсекаются по lms_record_id.
  Будущие сроки не дают модели «заглянуть вперёд»: признаки учитывают только задания
  со сроком до даты расчёта (app/analytics/features.py).
"""

import csv
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from app.integration.connectors.base import LmsRecord

# Имена файлов совпадают с scripts/prepare_oulad.py
VLE_DAILY = "vle_daily.csv"
STUDENT_ASSESSMENTS = "student_assessments.csv"
ASSESSMENTS = "assessments.csv"

# Тип события «сдана работа» — в OULAD его нет среди материалов VLE, он берётся из studentAssessment
SUBMISSION_TYPE = "submission"


def course_day_to_datetime(course: str, day: int, presentation_start: dict[str, date]) -> datetime:
    """'DDD-2014J', 5 → 2026-09-06 00:00 UTC (при начале 2014J = 2026-09-01). Точность — день."""
    presentation = course.split("-", 1)[1]
    start = presentation_start[presentation]
    return datetime.combine(start + timedelta(days=day), time.min, tzinfo=UTC)


# Детерминированные lms_record_id: одна и та же запись OULAD всегда даёт один и тот же ключ (FR-03)
def vle_record_id(course: str, id_student: str, id_site: str, day: int) -> str:
    return f"vle:{course}:{id_student}:{id_site}:{day}"


def assessment_record_id(id_assessment: str, id_student: str) -> str:
    return f"asm:{id_assessment}:{id_student}"


def submission_record_id(id_assessment: str, id_student: str) -> str:
    return f"sub:{id_assessment}:{id_student}"


def plan_record_id(id_assessment: str) -> str:
    return f"plan:{id_assessment}"


class OuladConnector:
    def __init__(self, data_dir: Path, presentations: list[str], presentation_start: dict[str, date]):
        self.data_dir = data_dir
        self.presentations = set(presentations)
        self.presentation_start = presentation_start

    def _rows(self, name: str) -> Iterator[dict]:
        with open(self.data_dir / name, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row["course"] in self.presentations:
                    yield row

    def fetch(self, updated_from: datetime | None, until: datetime) -> Iterator[LmsRecord]:
        def in_window(moment: datetime) -> bool:
            return (updated_from is None or moment >= updated_from) and moment < until

        # План контроля: только задания с известным сроком (у экзамена в OULAD срок бывает пустым)
        assessments = list(self._rows(ASSESSMENTS))
        for row in assessments:
            if not row["date"].strip():
                continue
            yield LmsRecord(
                kind="assessment", lms_record_id=plan_record_id(row["id_assessment"]),
                student_external_id="", course_id=row["course"],
                occurred_at=course_day_to_datetime(row["course"], int(row["date"]), self.presentation_start),
                lms_type=row["assessment_type"], assessment_id=row["id_assessment"],
                weight=row["weight"] or None)

        # Клики по материалам VLE: файл отсортирован по курсу и дню — данные идут «по дням курса»
        for row in self._rows(VLE_DAILY):
            moment = course_day_to_datetime(row["course"], int(row["date"]), self.presentation_start)
            if in_window(moment):
                yield LmsRecord(
                    kind="activity",
                    lms_record_id=vle_record_id(row["course"], row["id_student"], row["id_site"],
                                                int(row["date"])),
                    student_external_id=row["id_student"], course_id=row["course"], occurred_at=moment,
                    lms_type=row["activity_type"], action_count=int(row["sum_click"]))

        # Оценки и факт сдачи работы — по дате сдачи (date_submitted)
        assessment_type = {r["id_assessment"]: r["assessment_type"] for r in assessments}
        for row in self._rows(STUDENT_ASSESSMENTS):
            moment = course_day_to_datetime(row["course"], int(row["date_submitted"]),
                                            self.presentation_start)
            if not in_window(moment):
                continue
            common = {"student_external_id": row["id_student"], "course_id": row["course"],
                      "occurred_at": moment}
            yield LmsRecord(kind="activity", lms_type=SUBMISSION_TYPE,
                            lms_record_id=submission_record_id(row["id_assessment"], row["id_student"]),
                            **common)
            yield LmsRecord(kind="exam", lms_type=assessment_type.get(row["id_assessment"], ""),
                            lms_record_id=assessment_record_id(row["id_assessment"], row["id_student"]),
                            score=row["score"] or None, assessment_id=row["id_assessment"], **common)
