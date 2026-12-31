"""Синхронизация с LMS (FR-01 – FR-03): журнал sync_job, загрузка, очистка, защита от дублей.

Как устроена загрузка одного задания:
1. Записи из коннектора проходят очистку в Python (mapping.clean) и одной командой COPY
   попадают во временную таблицу stg_lms_record — это на порядок быстрее INSERT по строке.
2. Отбракованные записи (ошибка очистки, неизвестный курс или студент) — в integration.sync_error.
3. Остальные вставляются в assessment (план контроля, V4), activity, exam_result
   с ON CONFLICT (lms_record_id) DO NOTHING:
   запись, которая уже загружена, тихо пропускается. Поэтому повторная синхронизация
   за тот же период не создаёт дублей, а records_loaded = число реально новых строк.
Всё задание — одна транзакция: при ошибке не остаётся «половины» загрузки, статус → FAILED.
"""

import logging
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime

from sqlalchemy import exists, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.analytics import prediction
from app.core.db import SessionFactory
from app.core.errors import ProblemException
from app.integration.connectors.base import LmsConnector
from app.integration.mapping import MAX_SCORE, clean
from app.integration.models import FAILED, RUNNING, SUCCESS, SyncJob
from app.notifications.admin import sync_failed

logger = logging.getLogger("edustat.integration")

# Задание в статусе RUNNING дольше этого считается прерванным (например, сервер перезапустили
# во время загрузки) и не блокирует новый запуск
STALE_AFTER = timedelta(hours=1)


def end_of_simulation_day(simulation_date: date) -> datetime:
    """Верхняя граница (не включительно) для записей LMS: конец дня симуляции."""
    return datetime.combine(simulation_date + timedelta(days=1), dtime.min, tzinfo=UTC)


def start_job(session: Session, lms_source: str, now: datetime | None = None) -> SyncJob:
    """Создаёт задание RUNNING (FR-02). Если по источнику уже идёт синхронизация — 409."""
    now = now or datetime.now(UTC)
    stale = session.scalars(select(SyncJob).where(
        SyncJob.lms_source == lms_source, SyncJob.status == RUNNING,
        SyncJob.started_at < now - STALE_AFTER).with_for_update()).all()
    for job in stale:
        job.status, job.finished_at = FAILED, now
        job.error_message = "Синхронизация прервана: задание не завершилось за отведённое время"
        sync_failed(session, job, job.error_message)
        logger.warning("sync_job %s помечено FAILED как зависшее", job.sync_job_id)

    conflict = _running_conflict(lms_source)
    if session.scalar(select(exists().where(SyncJob.lms_source == lms_source, SyncJob.status == RUNNING))):
        raise conflict
    job = SyncJob(lms_source=lms_source, status=RUNNING)
    session.add(job)
    try:
        session.commit()
    except IntegrityError as exc:  # параллельный запрос успел раньше: сработал uq_sync_job_single_running
        session.rollback()
        raise conflict from exc
    return job


def _running_conflict(lms_source: str) -> ProblemException:
    return ProblemException(409, f"Синхронизация по источнику «{lms_source}» уже выполняется", "Conflict")


def run_job(session_factory: SessionFactory, sync_job_id: int, connector: LmsConnector,
            updated_from: datetime | None, until: datetime) -> None:
    """Фоновая часть: загружает данные и переводит задание в SUCCESS или FAILED."""
    with session_factory() as session:
        started = time.monotonic()
        try:
            lms_source = session.get(SyncJob, sync_job_id).lms_source
            if updated_from is None:
                updated_from = watermark(session, lms_source)
            loaded = load(session, sync_job_id, connector, updated_from, until)
            job = session.get(SyncJob, sync_job_id, with_for_update=True, populate_existing=True)
            if job.status != RUNNING:
                # Другой запуск уже закрыл зависшее задание. Не сохраняем запоздавшую загрузку.
                session.rollback()
                return
            job.status, job.records_loaded = SUCCESS, loaded
        except Exception as exc:
            logger.exception("sync_job %s завершилось ошибкой", sync_job_id)
            session.rollback()
            job = session.get(SyncJob, sync_job_id, with_for_update=True, populate_existing=True)
            if job.status != RUNNING:
                return
            job.status, job.error_message = FAILED, f"{type(exc).__name__}: {exc}"[:2000]
            if isinstance(exc, FileNotFoundError):
                reason = "Исходный файл недоступен."
            elif isinstance(exc, ConnectionError):
                reason = "Не удалось подключиться к LMS."
            else:
                reason = "Не удалось загрузить данные. Подробности в журнале синхронизаций."
            sync_failed(session, job, reason)
        job.finished_at = datetime.now(UTC)
        session.commit()
        logger.info("sync_job %s: %s, загружено %s записей за %.1f с", sync_job_id, job.status,
                    job.records_loaded, time.monotonic() - started)
        if job.status == SUCCESS and job.records_loaded:
            recalculate_after_sync(session, sync_job_id, (until - timedelta(days=1)).date())


def recalculate_after_sync(session: Session, sync_job_id: int, as_of: date) -> None:
    """FR-07, сценарий 1 (раздел 5.6.1): после успешной синхронизации — прогноз по затронутым парам.

    Синхронизация к этому моменту уже зафиксирована как SUCCESS: ошибка прогноза не должна
    «откатить» загруженные данные, поэтому о ней сообщаем отдельно. Пересчитать можно потом
    через POST /predictions/recalculate."""
    try:
        scope = prediction.affected_scope(session, sync_job_id)
        result = prediction.recalculate(session, as_of, scope)
    except Exception:
        session.rollback()
        logger.exception("sync_job %s: прогноз после синхронизации не рассчитан", sync_job_id)
        result = None
    prediction.report_result(session, f"Расчёт после синхронизации №{sync_job_id}", result)


def watermark(session: Session, lms_source: str) -> datetime | None:
    """С какого момента грузить, если updated_from не передан (инкрементальная загрузка, FR-01):
    дата последней уже загруженной записи источника. Этот день читается повторно —
    уже загруженные записи отсекутся по lms_record_id."""
    return session.execute(text("""
        SELECT max(m) FROM (
            SELECT max(a.occurred_at) AS m FROM integration.activity a
              JOIN integration.sync_job j USING (sync_job_id) WHERE j.lms_source = :src
            UNION ALL
            SELECT max(e.exam_date) FROM integration.exam_result e
              JOIN integration.sync_job j USING (sync_job_id) WHERE j.lms_source = :src
        ) t"""), {"src": lms_source}).scalar()


_STAGING_COLUMNS = ("kind", "lms_record_id", "student_ext", "course", "occurred_at", "lms_type",
                    "action_count", "raw_score", "assessment_ext", "raw_weight", "mapped_type", "score",
                    "reason")


def load(session: Session, sync_job_id: int, connector: LmsConnector,
         updated_from: datetime | None, until: datetime) -> int:
    """Загружает записи коннектора за [updated_from, until). Возвращает число новых записей."""
    session.execute(text("DROP TABLE IF EXISTS stg_lms_record"))
    session.execute(text("""
        CREATE TEMP TABLE stg_lms_record (
            kind text, lms_record_id text, student_ext text, course text, occurred_at timestamptz,
            lms_type text, action_count integer, raw_score text, assessment_ext text, raw_weight text,
            mapped_type text, score numeric(5,2), reason text)"""))

    received = 0
    raw = session.connection().connection.driver_connection  # psycopg 3: COPY через тот же коннект
    with raw.cursor() as cur, cur.copy(
            f"COPY stg_lms_record ({', '.join(_STAGING_COLUMNS)}) FROM STDIN") as copy:
        for record in connector.fetch(updated_from, until):
            cleaned = clean(record)
            copy.write_row((record.kind, record.lms_record_id, record.student_external_id,
                            record.course_id, record.occurred_at, record.lms_type, record.action_count,
                            record.score, record.assessment_id, record.weight,
                            cleaned.mapped_type, cleaned.score, cleaned.reason))
            received += 1
    session.execute(text("ANALYZE stg_lms_record"))

    params = {"job": sync_job_id}
    # Студент и курс сопоставляются по внешним id LMS (FR-03); не нашлось — запись в журнал ошибок.
    # Задание плана контроля относится к курсу, а не к студенту — студент для него не проверяется
    session.execute(text("""
        CREATE TEMP TABLE stg_matched AS
        SELECT s.*, st.student_id, su.subject_id,
               COALESCE(s.reason, CASE WHEN su.subject_id IS NULL THEN 'UNKNOWN_COURSE'
                                       WHEN st.student_id IS NULL AND s.kind <> 'assessment'
                                       THEN 'UNKNOWN_STUDENT' END) AS final_reason
          FROM stg_lms_record s
          LEFT JOIN academic.subject su ON su.lms_course_id = s.course
          LEFT JOIN academic.student st ON st.lms_external_id = s.student_ext"""))
    rejected = session.execute(text("""
        INSERT INTO integration.sync_error (sync_job_id, lms_record_id, reason, payload)
        SELECT :job, lms_record_id, final_reason,
               jsonb_build_object('kind', kind, 'student_external_id', student_ext, 'course_id', course,
                                  'occurred_at', occurred_at, 'lms_type', lms_type,
                                  'action_count', action_count, 'score', raw_score,
                                  'assessment_id', assessment_ext, 'weight', raw_weight)
          FROM stg_matched WHERE final_reason IS NOT NULL"""), params).rowcount

    # План — раньше результатов: результат ссылается на задание плана (exam_result.assessment_id)
    assessments = session.execute(text("""
        INSERT INTO integration.assessment
               (subject_id, sync_job_id, lms_assessment_id, assessment_type, due_at, weight)
        SELECT subject_id, :job, assessment_ext, mapped_type, occurred_at, score
          FROM stg_matched WHERE kind = 'assessment' AND final_reason IS NULL
        ON CONFLICT (lms_assessment_id) DO NOTHING"""), params).rowcount
    # Результаты, загруженные раньше своего задания плана (например, до миграции V4), остались без
    # связи: ON CONFLICT DO NOTHING их не обновляет. Когда LMS присылает такой результат повторно,
    # связь дозаполняется — для этого после V4 достаточно одной полной синхронизации
    relinked = session.execute(text("""
        UPDATE integration.exam_result e SET assessment_id = a.assessment_id
          FROM stg_matched m
          JOIN integration.assessment a
            ON a.lms_assessment_id = m.assessment_ext AND a.subject_id = m.subject_id
         WHERE m.kind = 'exam' AND m.final_reason IS NULL
           AND e.lms_record_id = m.lms_record_id AND e.assessment_id IS NULL"""), params).rowcount
    activities = session.execute(text("""
        INSERT INTO integration.activity
               (student_id, subject_id, sync_job_id, lms_record_id, activity_type, action_count, occurred_at)
        SELECT student_id, subject_id, :job, lms_record_id, mapped_type, action_count, occurred_at
          FROM stg_matched WHERE kind = 'activity' AND final_reason IS NULL
        ON CONFLICT (lms_record_id) DO NOTHING"""), params).rowcount
    exams = session.execute(text(f"""
        INSERT INTO integration.exam_result
               (student_id, subject_id, sync_job_id, lms_record_id, exam_type, score, max_score, exam_date,
                assessment_id)
        SELECT m.student_id, m.subject_id, :job, m.lms_record_id, m.mapped_type, m.score, {MAX_SCORE},
               m.occurred_at, a.assessment_id
          FROM stg_matched m
          LEFT JOIN integration.assessment a
                 ON a.lms_assessment_id = m.assessment_ext AND a.subject_id = m.subject_id
         WHERE m.kind = 'exam' AND m.final_reason IS NULL
        ON CONFLICT (lms_record_id) DO NOTHING"""), params).rowcount

    session.execute(text("DROP TABLE stg_matched, stg_lms_record"))
    loaded = assessments + activities + exams
    logger.info("sync_job %s: получено %s, новых %s (assessment %s, activity %s, exam_result %s), "
                "дублей пропущено %s, отбраковано %s, связей с планом восстановлено %s", sync_job_id,
                received, loaded, assessments, activities, exams, received - loaded - rejected, rejected,
                relinked)
    return loaded
