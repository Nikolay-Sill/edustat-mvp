"""Импорт контингента из подготовленного OULAD: студенты, группы, дисциплины, закрепления (FR-05).

Запуск из папки backend (после scripts.seed и scripts.prepare_oulad):
    python -m scripts.import_contingent

Почему отдельный скрипт, а не часть синхронизации: в целевой архитектуре контингент ведёт
Academic Service, а LMS присылает только цифровой след. Синхронизация (FR-01 – FR-03) лишь
сопоставляет записи LMS со студентами по lms_external_id; если студента нет в контингенте,
запись отбраковывается в integration.sync_error.

Персональных данных в OULAD нет, поэтому ФИО, e-mail и дата рождения синтетические:
генератор с зерном = id_student, то есть у студента при каждом запуске одно и то же ФИО.
Скрипт идемпотентный: существующие студенты (по lms_external_id) не создаются повторно.
"""

import argparse
import csv
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.academic.models import Staff, StaffSubject, Student, StudyGroup, Subject
from app.core.config import get_settings
from app.core.db import get_sessionmaker
from scripts.prepare_oulad import STUDENTS
from scripts.seed import _FEMALE, _MALE, _PATRONYMICS, _SURNAMES, get_or_create, seed

GROUP_SIZE = 30
TEACHER_EMAIL = "petrova@edu.example.ru"


@dataclass(frozen=True)
class CourseMapping:
    """Как презентация OULAD выглядит в справочниках EduStat."""

    subject_name: str
    total_hours: int
    control_form: str
    group_prefix: str   # ИНБО-NN-24
    group_year: str
    course: int
    specialization: str


# Порядок важен: студент, который есть в нескольких курсах, попадает в группу первого из них
# (текущий семестр важнее архива).
COURSES = {
    "DDD-2014J": CourseMapping("Базы данных", 144, "EXAM", "ИНБО", "24", 3,
                               "09.03.04 Программная инженерия"),
    "AAA-2014J": CourseMapping("Программирование на Python", 108, "GRADED_CREDIT", "ИКБО", "25", 2,
                               "09.03.01 Информатика и вычислительная техника"),
    # Прошлый учебный год: данные для обучения модели (этап 3). Студенты уже на 4-м курсе
    "DDD-2013J": CourseMapping("Базы данных (архив 2025/26)", 144, "EXAM", "ИНБО", "23", 4,
                               "09.03.04 Программная инженерия"),
}

# age_band OULAD → диапазон возраста на дату симуляции
_AGE_RANGES = {"0-35": (18, 26), "35-55": (35, 55), "55<=": (55, 65)}


def _person(id_student: int, gender: str, age_band: str, today: date) -> dict:
    """Синтетические ФИО, e-mail и дата рождения; детерминированы по id_student."""
    rnd = random.Random(id_student)
    female = gender == "F"
    surname = rnd.choice(_SURNAMES)[int(female)]
    name = rnd.choice(_FEMALE if female else _MALE)
    patronymic = rnd.choice(_PATRONYMICS)[int(female)]
    low, high = _AGE_RANGES.get(age_band, (18, 26))
    age_days = rnd.randrange(low * 365, (high + 1) * 365)
    return {
        "full_name": f"{surname} {name} {patronymic}",
        "email": f"oulad{id_student}@edu.example.ru",
        "birth_date": today - timedelta(days=age_days),
    }


def read_students(interim_dir: Path, presentations: list[str]) -> dict[str, list[dict]]:
    """Студенты по курсам из data/interim/students.csv."""
    by_course: dict[str, list[dict]] = {course: [] for course in presentations}
    with open(interim_dir / STUDENTS, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["course"] in by_course:
                by_course[row["course"]].append(row)
    return by_course


def import_contingent(session: Session, interim_dir: Path, presentations: list[str],
                      today: date) -> dict[str, int]:
    """Создаёт дисциплины, группы, студентов и закрепления. Возвращает число созданных записей."""
    seed(session, demo_students=False)  # дисциплины и преподаватели из справочника этапа 1
    created = {"subject": 0, "study_group": 0, "student": 0, "staff_subject": 0}
    teacher = session.scalars(select(Staff).filter_by(email=TEACHER_EMAIL)).one()
    by_course = read_students(interim_dir, presentations)
    ordered = [c for c in COURSES if c in presentations]

    subjects: dict[str, Subject] = {}
    for course in ordered:
        m = COURSES[course]
        subject, new = get_or_create(session, Subject, {"subject_name": m.subject_name},
                                     {"total_hours": m.total_hours, "control_form": m.control_form})
        subject.lms_course_id = course  # сопоставление «курс LMS → дисциплина»
        subjects[course] = subject
        created["subject"] += new

    existing = {s.lms_external_id: s for s in session.scalars(
        select(Student).where(Student.lms_external_id.not_like("DEMO-%")))}
    group_of: dict[str, int] = {lms_id: s.group_id for lms_id, s in existing.items()}

    for course in ordered:
        m = COURSES[course]
        newcomers = sorted((r for r in by_course[course] if r["id_student"] not in group_of),
                           key=lambda r: int(r["id_student"]))
        # Номер группы продолжает уже существующие группы потока (ИНБО-01-24 и -02-24 из seed заняты
        # демо-студентами, поэтому студенты OULAD начинаются с ИНБО-03-24)
        taken = session.scalars(select(StudyGroup.group_name).where(
            StudyGroup.group_name.like(f"{m.group_prefix}-%-{m.group_year}"))).all()
        start = 1 + max((int(name.split("-")[1]) for name in taken), default=0)
        for i in range(0, len(newcomers), GROUP_SIZE):
            number = start + i // GROUP_SIZE
            group, new = get_or_create(
                session, StudyGroup, {"group_name": f"{m.group_prefix}-{number:02d}-{m.group_year}"},
                {"course": m.course, "specialization": m.specialization})
            created["study_group"] += new
            for row in newcomers[i:i + GROUP_SIZE]:
                person = _person(int(row["id_student"]), row["gender"], row["age_band"], today)
                session.add(Student(group_id=group.group_id, lms_external_id=row["id_student"], **person))
                group_of[row["id_student"]] = group.group_id
                created["student"] += 1
        session.flush()

    # Закрепления: преподаватель ведёт дисциплину курса во всех группах, где учатся его студенты
    pairs = {(subjects[course].subject_id, group_of[r["id_student"]])
             for course in ordered for r in by_course[course]}
    for subject_id, group_id in sorted(pairs):
        _, new = get_or_create(session, StaffSubject, {
            "staff_id": teacher.staff_id, "subject_id": subject_id, "group_id": group_id})
        created["staff_subject"] += new

    session.commit()
    return created


def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Импорт контингента из OULAD (FR-05)")
    parser.add_argument("--interim", type=Path, default=settings.oulad_interim_dir)
    args = parser.parse_args()

    with get_sessionmaker()() as session:
        created = import_contingent(session, args.interim, settings.oulad_presentations,
                                    settings.simulation_date)
    print("Создано записей:", ", ".join(f"{table}={n}" for table, n in created.items()))


if __name__ == "__main__":
    main()
