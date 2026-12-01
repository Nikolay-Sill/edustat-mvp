"""Интерфейс коннектора LMS (FR-01).

Коннектор — это адаптер к API конкретной LMS. Он отдаёт записи «как есть» в терминах LMS:
внешний id студента и курса, тип события LMS, балл строкой. Очистка и сопоставление
со справочниками (FR-03) — забота сервиса синхронизации, а не коннектора: так их не нужно
повторять для каждой новой LMS.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

RecordKind = Literal["activity", "exam"]


@dataclass(frozen=True)
class LmsRecord:
    kind: RecordKind
    lms_record_id: str          # детерминированный ключ записи в LMS — по нему отсекаются дубли
    student_external_id: str    # → academic.student.lms_external_id
    course_id: str              # → academic.subject.lms_course_id
    occurred_at: datetime
    lms_type: str               # тип материала (activity) или вида контроля (exam) в терминах LMS
    action_count: int = 1       # activity: число действий
    score: str | None = None    # exam: балл как пришёл из LMS (может быть пустым)


class LmsConnector(Protocol):
    def fetch(self, updated_from: datetime | None, until: datetime) -> Iterator[LmsRecord]:
        """Записи с occurred_at в [updated_from, until). updated_from=None — с самого начала."""
        ...
