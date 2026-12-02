"""Подготовка подмножества OULAD для мок-коннектора LMS (этап 2, FR-01).

Запуск из папки backend:
    python -m scripts.prepare_oulad

Что делает:
1. Оставляет только презентации из EDUSTAT_OULAD_PRESENTATIONS (по умолчанию DDD-2013J, DDD-2014J,
   AAA-2014J) — вместо 10,6 млн строк studentVle около 1,4 млн.
2. Суммирует повторы в studentVle: ключ «студент + материал + день» в сырых данных встречается
   до 6 раз. После суммирования ключ уникален, и из него строится детерминированный lms_record_id.
3. Подставляет тип материала из vle.csv и сортирует активность по дню курса — коннектору так
   проще отдавать данные порциями «по дням».

Результат — data/interim/*.csv (в .gitignore). Скрипт читает сырые CSV одним проходом,
поэтому его достаточно запустить один раз после скачивания OULAD.
"""

import argparse
import csv
import time
from collections import defaultdict
from pathlib import Path

from app.core.config import get_settings

# Имена файлов подготовленного набора — их же читают коннектор и import_contingent
STUDENTS = "students.csv"
ASSESSMENTS = "assessments.csv"
STUDENT_ASSESSMENTS = "student_assessments.csv"
VLE_DAILY = "vle_daily.csv"
COURSES = "courses.csv"


def presentation_key(code_module: str, code_presentation: str) -> str:
    """'DDD', '2014J' → 'DDD-2014J' — так курс называется в конфиге и в lms_course_id."""
    return f"{code_module}-{code_presentation}"


def _read(path: Path):
    with open(path, newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def _write(path: Path, header: list[str], rows) -> int:
    count = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def prepare(raw_dir: Path, out_dir: Path, presentations: list[str]) -> dict[str, int]:
    """Готовит data/interim из сырых CSV OULAD. Возвращает число строк по файлам."""
    wanted = set(presentations)
    out_dir.mkdir(parents=True, exist_ok=True)
    stats: dict[str, int] = {}

    def keep(row) -> bool:
        return presentation_key(row["code_module"], row["code_presentation"]) in wanted

    stats[COURSES] = _write(out_dir / COURSES, ["course", "length_days"], (
        (presentation_key(r["code_module"], r["code_presentation"]), r["module_presentation_length"])
        for r in _read(raw_dir / "courses.csv") if keep(r)))

    # Контингент: studentInfo + даты регистрации из studentRegistration
    registration = {
        (r["code_module"], r["code_presentation"], r["id_student"]): r
        for r in _read(raw_dir / "studentRegistration.csv") if keep(r)
    }
    stats[STUDENTS] = _write(
        out_dir / STUDENTS,
        ["course", "id_student", "gender", "age_band", "final_result",
         "date_registration", "date_unregistration"],
        ((presentation_key(r["code_module"], r["code_presentation"]), r["id_student"], r["gender"],
          r["age_band"], r["final_result"],
          registration[(r["code_module"], r["code_presentation"], r["id_student"])]["date_registration"],
          registration[(r["code_module"], r["code_presentation"], r["id_student"])]["date_unregistration"])
         for r in _read(raw_dir / "studentInfo.csv") if keep(r)))

    assessments = {r["id_assessment"]: r for r in _read(raw_dir / "assessments.csv") if keep(r)}
    stats[ASSESSMENTS] = _write(
        out_dir / ASSESSMENTS, ["course", "id_assessment", "assessment_type", "date", "weight"],
        ((presentation_key(a["code_module"], a["code_presentation"]), a["id_assessment"],
          a["assessment_type"], a["date"], a["weight"]) for a in assessments.values()))

    stats[STUDENT_ASSESSMENTS] = _write(
        out_dir / STUDENT_ASSESSMENTS,
        ["course", "id_assessment", "id_student", "date_submitted", "is_banked", "score"],
        ((presentation_key(assessments[r["id_assessment"]]["code_module"],
                           assessments[r["id_assessment"]]["code_presentation"]),
          r["id_assessment"], r["id_student"], r["date_submitted"], r["is_banked"], r["score"])
         for r in _read(raw_dir / "studentAssessment.csv") if r["id_assessment"] in assessments))

    # Тип материала: vle.csv содержит все материалы, в том числе неотобранных курсов
    site_type = {r["id_site"]: r["activity_type"] for r in _read(raw_dir / "vle.csv") if keep(r)}

    # Суммирование повторов «студент + материал + день». Ключи — числа, чтобы словарь занимал меньше памяти
    clicks: dict[tuple[str, int, int, int], int] = defaultdict(int)
    raw_rows = 0
    for r in _read(raw_dir / "studentVle.csv"):
        if not keep(r):
            continue
        raw_rows += 1
        key = (presentation_key(r["code_module"], r["code_presentation"]),
               int(r["date"]), int(r["id_student"]), int(r["id_site"]))
        clicks[key] += int(r["sum_click"])
    stats["studentVle (сырых строк)"] = raw_rows

    stats[VLE_DAILY] = _write(
        out_dir / VLE_DAILY, ["course", "date", "id_student", "id_site", "activity_type", "sum_click"],
        ((course, day, student, site, site_type.get(str(site), ""), total)
         for (course, day, student, site), total in sorted(clicks.items(), key=lambda kv: kv[0][:2])))
    return stats


def main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Подготовка подмножества OULAD (этап 2)")
    parser.add_argument("--raw", type=Path, default=settings.oulad_raw_dir, help="папка с CSV OULAD")
    parser.add_argument("--out", type=Path, default=settings.oulad_interim_dir, help="куда сохранить")
    args = parser.parse_args()

    started = time.monotonic()
    stats = prepare(args.raw, args.out, settings.oulad_presentations)
    for name, count in stats.items():
        print(f"{name}: {count}")
    print(f"Готово за {time.monotonic() - started:.0f} с, результат в {args.out}")


if __name__ == "__main__":
    main()
