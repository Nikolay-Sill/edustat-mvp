"""Очистка записей LMS (FR-03): приведение типов к справочникам спецификации и проверка значений.

Здесь только проверки, которым не нужна база. Сопоставление студента и курса со справочниками
(UNKNOWN_STUDENT, UNKNOWN_COURSE) делается в SQL при загрузке — так быстрее на миллионе строк.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.integration.connectors.base import LmsRecord
from app.integration.connectors.oulad import SUBMISSION_TYPE

# 20 типов материалов VLE OULAD → 5 значений activity_type из спецификации (docs/deviations.md, п. 7)
ACTIVITY_TYPES: dict[str, str] = {
    "homepage": "LOGIN",  # в OULAD нет событий входа; заход на главную курса — ближайший аналог
    "quiz": "TEST_ATTEMPT",
    "externalquiz": "TEST_ATTEMPT",
    "questionnaire": "TEST_ATTEMPT",
    "forumng": "FORUM_POST",
    "oucollaborate": "FORUM_POST",
    "ouelluminate": "FORUM_POST",
    "ouwiki": "FORUM_POST",
    SUBMISSION_TYPE: "ASSIGNMENT_SUBMIT",
    **{t: "VIEW_MATERIAL" for t in (
        "resource", "oucontent", "subpage", "url", "page", "glossary", "dataplus", "dualpane",
        "folder", "htmlactivity", "sharedsubpage", "repeatactivity")},
}

# Вид контроля OULAD → exam_type: TMA — работа, проверяемая преподавателем; CMA — компьютерный тест
EXAM_TYPES: dict[str, str] = {"TMA": "CONTROL_WORK", "CMA": "TEST", "Exam": "EXAM"}

MAX_SCORE = Decimal(100)  # в OULAD все баллы по шкале 0–100


@dataclass(frozen=True)
class Cleaned:
    """Результат очистки: либо тип и балл для загрузки, либо причина отбраковки."""

    mapped_type: str | None = None
    score: Decimal | None = None   # exam: балл; assessment: вес задания
    reason: str | None = None


def clean(record: LmsRecord) -> Cleaned:
    if record.kind == "activity":
        mapped = ACTIVITY_TYPES.get(record.lms_type)
        return Cleaned(mapped_type=mapped) if mapped else Cleaned(reason="UNKNOWN_ACTIVITY_TYPE")

    exam_type = EXAM_TYPES.get(record.lms_type)
    if exam_type is None:
        return Cleaned(reason="UNKNOWN_ACTIVITY_TYPE")
    if record.kind == "assessment":  # задание плана контроля (V4): тип и вес 0–100
        weight = _decimal(record.weight or "0")
        if weight is None or not (0 <= weight <= MAX_SCORE):
            return Cleaned(reason="INVALID_SCORE")
        return Cleaned(mapped_type=exam_type, score=weight)
    if record.score is None or not record.score.strip():
        return Cleaned(reason="MISSING_SCORE")
    score = _decimal(record.score)
    if score is None or not (0 <= score <= MAX_SCORE):
        return Cleaned(reason="INVALID_SCORE")
    return Cleaned(mapped_type=exam_type, score=score)


def _decimal(value: str) -> Decimal | None:
    """Строка → конечное Decimal; None, если это не число (NaN и Infinity Decimal тоже принимает)."""
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None
