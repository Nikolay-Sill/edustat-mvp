"""Синтетические ситуации для показа EduStat. Вызываются только на новой копии БД."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.academic.models import Staff, StudyGroup
from app.analytics.prediction import load_active_model
from app.analytics.weekly import monday, weekly_metrics
from app.auth.access import AppUser
from app.core.config import get_settings
from app.integration.models import SyncJob
from app.notifications.admin import notify_admins, sync_failed
from app.notifications.models import Notice
from app.reporting.access import snapshot
from app.reporting.models import Filters, Job
from app.risk_cases.models import Case
from app.risk_cases.service import notify, remind_overdue
from app.risk_cases.transitions import transition

GROUPS = ("ИНБО-05-24", "ИНБО-29-24", "ИНБО-30-24", "ИКБО-11-25")
LESSONS = (
    ("Консультация", "Разберём ошибки в последней работе."),
    ("Индивидуальный график", "Согласованы два срока сдачи лабораторных работ."),
    ("Дополнительное занятие", "Студент попросил разобрать сложную тему."),
    ("Повторное тестирование", "Выдан тренировочный вариант теста."),
    ("Разбор заданий", "На следующей встрече проверим исправления."),
)
REASONS = (
    "Студент дважды не пришёл на консультацию. Прошу связаться с куратором.",
    "Индивидуальный график не выполнен. Требуется новый срок аттестации.",
    "Задолженность сохраняется после дополнительного занятия. Нужна помощь деканата.",
    "Повторный тест не пройден. Прошу назначить пересдачу.",
    "Студент не представил исправленную работу. Прошу согласовать дальнейшие действия.",
)
FALSE_ALARMS = (
    "Работы сданы очно, результаты ещё не отражены в LMS.",
    "Студент выполнял задания в другой учебной группе.",
    "Часть активности проходила на очном практикуме.",
    "Преподаватель принял индивидуальный проект вместо теста.",
    "Результаты переноса оценок проверены вручную.",
)
DECISIONS = ("Назначена встреча с куратором.", "Согласован новый срок аттестации.",
             "Утверждён план ликвидации задолженности.", "Назначена повторная аттестация.")


def require(ok, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def people(db: Session) -> dict[str, Staff]:
    users = dict(db.execute(select(AppUser.login, Staff).join(Staff).where(AppUser.is_active)).all())
    for name, role in (("petrova", "TEACHER"), ("volkov", "DEAN_OFFICE"), ("orlov", "ADMIN")):
        require(name in users and users[name].role == role, f"Проверьте учётную запись {name}")
    return users


def candidates(db: Session, teacher: int) -> list[tuple[int, datetime]]:
    # По очереди берём случаи из четырёх групп. №67 остаётся для живой демонстрации.
    rows = db.execute(text("""
        SELECT c.risk_case_id, g.group_name, min(h.created_at) AS first_high
          FROM analytics.risk_case c
          JOIN academic.student s ON s.student_id=c.student_id
          JOIN academic.study_group g ON g.group_id=s.group_id
          JOIN academic.staff_subject a ON a.group_id=g.group_id AND a.subject_id=c.subject_id
                                        AND a.staff_id=c.staff_id
          JOIN analytics.prediction p ON p.prediction_id=c.prediction_id
          JOIN analytics.prediction h ON h.student_id=c.student_id AND h.subject_id=c.subject_id
                                      AND h.risk_level='HIGH'
         WHERE c.staff_id=:teacher AND c.status='NEW' AND c.risk_case_id<>67
           AND p.risk_level='HIGH' AND g.group_name=ANY(:groups)
         GROUP BY c.risk_case_id, g.group_name ORDER BY c.risk_case_id
    """), {"teacher": teacher, "groups": list(GROUPS)}).all()
    pools = [[(i, dt) for i, group, dt in rows if group == name] for name in GROUPS]
    require(all(pools) and len(rows) >= 30, "Нужны четыре группы и 30 новых случаев HIGH у petrova")
    return [pool[i] for i in range(max(map(len, pools))) for pool in pools if i < len(pool)][:30]


def advance(db: Session, case: Case, index: int, first_high: datetime, now: datetime) -> None:
    """Распределение 30 случаев — 10 в работе, 7 переданы, 8 закрыты, 5 ложных."""
    measure, note = LESSONS[index % len(LESSONS)]
    case.created_at = first_high
    if index >= 25:
        transition(case, "FALSE_POSITIVE", comment=FALSE_ALARMS[index - 25])
        return
    transition(case, "IN_PROGRESS", measure=measure, comment=note)
    days = 15 if index == 0 else 1 + index % 6
    case.in_progress_at = max(first_high, now - timedelta(days=days))
    if index < 10:
        return
    if index >= 21:
        transition(case, "RESOLVED", comment="Консультации завершены. Работы приняты преподавателем.")
        return
    transition(case, "ESCALATED", comment=REASONS[index % len(REASONS)])
    notify(db, case, "RISK_ESCALATED")
    if index >= 17:
        transition(case, "RESOLVED", comment=DECISIONS[index - 17])


def prepare(db: Session) -> None:
    users = people(db)
    teacher = users["petrova"]
    selected = candidates(db, teacher.staff_id)
    now = datetime.now(UTC)
    # При наличии истории дольше двух недель оставляем старейший случай в работе.
    # На свежей установке не создаём просрочку до первого прогноза HIGH.
    oldest = min(range(len(selected)), key=lambda i: selected[i][1])
    selected[0], selected[oldest] = selected[oldest], selected[0]
    # Ссылки на рабочие файлы, старые прочтения и сообщения не переносятся в демонстрацию.
    db.execute(delete(Job))
    db.execute(delete(Notice))
    for index, (case_id, first_high) in enumerate(selected):
        advance(db, db.get(Case, case_id), index, first_high, now)
    db.flush()
    # Завершённые эскалации уже просмотрены. По новым деканат ещё должен принять решение.
    archived = {f"/risk-cases/{i}" for i, _ in selected[17:21]}
    for notice in db.scalars(select(Notice)):
        notice.is_read = notice.link in archived
    fresh = list(db.scalars(select(Case).where(Case.status == "NEW", Case.staff_id == teacher.staff_id)
                            .order_by((Case.risk_case_id == 67).desc(), Case.risk_case_id).limit(4)))
    for case in fresh:
        notify(db, case, "RISK_DETECTED")
    remind_overdue(db)

    reason = "Демо: LMS не ответила за отведённое время."
    failed = SyncJob(lms_source="oulad", status="FAILED", error_message=reason,
                     started_at=now - timedelta(minutes=25), finished_at=now - timedelta(minutes=24))
    db.add(failed)
    db.flush()
    sync_failed(db, failed, reason)
    notify_admins(db, "PREDICTION_FAILED", "Ошибка расчёта прогнозов",
                  "Демо: для выбранной дисциплины недостаточно данных.", "/admin")
    db.flush()
    for notice in db.scalars(select(Notice).where(Notice.type.in_(["PREDICTION_FAILED", "RISK_DETECTED"]))):
        notice.is_read = notice.link != f"/risk-cases/{fresh[0].risk_case_id}"
    notify_admins(db, "PREDICTION_COMPLETED", "Пересчёт прогнозов завершён",
                  "Демо: прогнозы по группе ИНБО-05-24 готовы.", "/admin", users["orlov"].staff_id)

    group = db.scalar(select(StudyGroup.group_id).filter_by(group_name=GROUPS[0]))
    for login, kind in (("petrova", "GROUP_PERFORMANCE"), ("volkov", "RISK_SUMMARY")):
        staff = users[login]
        db.add(Job(staff_id=staff.staff_id, report_type=kind,
                   filters=snapshot(db, staff, Filters(group_ids=[group]))))


def inventory(db: Session) -> dict:
    """Контроль исходных данных и состояния сценария без выгрузки персональных данных."""
    teacher = people(db)["petrova"]
    model = load_active_model(db)
    for name in ("assessments", "courses", "students", "student_assessments", "vle_daily"):
        path = get_settings().oulad_interim_dir / f"{name}.csv"
        require(path.is_file() and path.stat().st_size, f"Нет данных LMS: {path}")
    stats = dict(db.execute(text("""
        SELECT (SELECT count(*) FROM academic.student) students,
               (SELECT count(*) FROM integration.activity) activities,
               (SELECT count(*) FROM integration.exam_result) scores,
               (SELECT count(*) FROM analytics.prediction) predictions,
               (SELECT count(*) FROM analytics.prediction_factor) factors,
               (SELECT count(*) FROM integration.sync_job) jobs
    """)).mappings().one())
    require(all(stats.values()), "Нет исходных данных или прогнозов")
    require(not db.scalar(select(SyncJob.sync_job_id).filter_by(status="RUNNING")),
            "Есть незавершённая синхронизация")
    stats["model"] = model.name
    group = db.scalar(select(StudyGroup.group_id).filter_by(group_name=GROUPS[0]))
    levels = dict(db.execute(text("""
        WITH latest AS (
            SELECT DISTINCT ON (p.student_id,p.subject_id) p.risk_level
            FROM analytics.prediction p JOIN academic.student s USING(student_id)
            JOIN academic.staff_subject a ON a.group_id=s.group_id AND a.subject_id=p.subject_id
            WHERE s.group_id=:g AND a.staff_id=:teacher
            ORDER BY p.student_id,p.subject_id,p.created_at DESC,p.prediction_id DESC
        ) SELECT risk_level, count(*) FROM latest GROUP BY risk_level
    """), {"g": group, "teacher": teacher.staff_id}).all())
    require(set(levels) == {"LOW", "MEDIUM", "HIGH"}, "В основной группе нет трёх уровней риска")
    stats["levels"] = levels
    end = get_settings().simulation_date
    weeks = weekly_metrics(db, [group], None, [], monday(end) - timedelta(weeks=7), end)[group]
    require(any(w.avg_score_pct is not None for w in weeks) and any(w.avg_actions_per_student for w in weeks),
            "Нет данных для графиков. Проверьте дату симуляции")
    stats["live"] = db.scalar(text("""
        SELECT c.risk_case_id FROM analytics.risk_case c JOIN academic.student s USING(student_id)
        JOIN analytics.prediction p ON p.prediction_id=c.prediction_id
        WHERE s.group_id=:g AND c.staff_id=:t AND c.status='NEW' AND p.risk_level='HIGH'
          AND (SELECT count(*) FROM analytics.prediction_factor f WHERE f.prediction_id=p.prediction_id)=3
        ORDER BY (c.risk_case_id=67) DESC,c.risk_case_id LIMIT 1
    """), {"g": group, "t": teacher.staff_id})
    require(stats["live"], "Нет нового случая с тремя факторами для демонстрации")
    stats["unread"] = db.scalar(text("""
        SELECT count(*) FROM notification.notification WHERE NOT is_read AND type <> 'REPORT_READY'
    """))
    stats["cases"] = dict(db.execute(text(
        "SELECT status, count(*) FROM analytics.risk_case GROUP BY status")).all())
    stats["notices"] = dict(db.execute(text(
        "SELECT type, count(*) FROM notification.notification WHERE type <> 'REPORT_READY' GROUP BY type"
    )).all())
    require(len(stats["cases"]) == 5, "Нужны все пять статусов случаев")
    require({"RISK_ESCALATED", "RISK_DETECTED", "SYNC_FAILED",
             "PREDICTION_FAILED", "PREDICTION_COMPLETED"} <= stats["notices"].keys(),
            "Не хватает уведомлений для демонстрации")
    return stats
