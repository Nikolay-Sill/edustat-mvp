"""Синхронизация с LMS (FR-01 – FR-03): журнал sync_job, загрузка, очистка, защита от дублей.

Как устроена загрузка одного задания:
1. Записи из коннектора проходят очистку в Python (mapping.clean) и одной командой COPY
   попадают во временную таблицу stg_lms_record — это на порядок быстрее INSERT по строке.
2. Отбракованные записи (ошибка очистки, неизвестный курс или студент) — в integration.sync_error.
3. Остальные вставляются в activity / exam_result с ON CONFLICT (lms_record_id) DO NOTHING:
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

from app.core.db import SessionFactory
from app.core.errors import ProblemException
from app.integration.connectors.base import LmsConnector
from app.integration.mapping import MAX_SCORE, clean
from app.integration.models import FAILED, RUNNING, SUCCESS, SyncJob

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
        SyncJob.started_at < now - STALE_AFTER)).all()
    for job in stale:
        job.status, job.finished_at = FAILED, now
        job.error_message = "Синхронизация прервана: задание не завершилось за отведённое время"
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
            job = session.get(SyncJob, sync_job_id)
            job.status, job.records_loaded = SUCCESS, loaded
        except Exception as exc:
            logger.exception("sync_job %s завершилось ошибкой", sync_job_id)
            session.rollback()
            job = session.get(SyncJob, sync_job_id)
            job.status, job.error_message = FAILED, f"{type(exc).__name__}: {exc}"[:2000]
        job.finished_at = datetime.now(UTC)
        session.commit()
        logger.info("sync_job %s: %s, загружено %s записей за %.1f с", sync_job_id, job.status,
                    job.records_loaded, time.monotonic() - started)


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
                    "action_count", "raw_score", "mapped_type", "score", "reason")


def load(session: Session, sync_job_id: int, connector: LmsConnector,
         updated_from: datetime | None, until: datetime) -> int:
    """Загружает записи коннектора за [updated_from, until). Возвращает число новых записей."""
    session.execute(text("DROP TABLE IF EXISTS stg_lms_record"))
    session.execute(text("""
        CREATE TEMP TABLE stg_lms_record (
            kind text, lms_record_id text, student_ext text, course text, occurred_at timestamptz,
            lms_type text, action_count integer, raw_score text,
            mapped_type text, score numeric(5,2), reason text)"""))

    received = 0
    raw = session.connection().connection.driver_connection  # psycopg 3: COPY через тот же коннект
    with raw.cursor() as cur, cur.copy(
            f"COPY stg_lms_record ({', '.join(_STAGING_COLUMNS)}) FROM STDIN") as copy:
        for record in connector.fetch(updated_from, until):
            cleaned = clean(record)
            copy.write_row((record.kind, record.lms_record_id, record.student_external_id,
                            record.course_id, record.occurred_at, record.lms_type, record.action_count,
                            record.score, cleaned.mapped_type, cleaned.score, cleaned.reason))
            received += 1
    session.execute(text("ANALYZE stg_lms_record"))

    params = {"job": sync_job_id}
    # Студент и курс сопоставляются по внешним id LMS (FR-03); не нашлось — запись в журнал ошибок
    session.execute(text("""
        CREATE TEMP TABLE stg_matched AS
        SELECT s.*, st.student_id, su.subject_id,
               COALESCE(s.reason, CASE WHEN su.subject_id IS NULL THEN 'UNKNOWN_COURSE'
                                       WHEN st.student_id IS NULL THEN 'UNKNOWN_STUDENT' END) AS final_reason
          FROM stg_lms_record s
          LEFT JOIN academic.subject su ON su.lms_course_id = s.course
          LEFT JOIN academic.student st ON st.lms_external_id = s.student_ext"""))
    rejected = session.execute(text("""
        INSERT INTO integration.sync_error (sync_job_id, lms_record_id, reason, payload)
        SELECT :job, lms_record_id, final_reason,
               jsonb_build_object('kind', kind, 'student_external_id', student_ext, 'course_id', course,
                                  'occurred_at', occurred_at, 'lms_type', lms_type,
                                  'action_count', action_count, 'score', raw_score)
          FROM stg_matched WHERE final_reason IS NOT NULL"""), params).rowcount

    activities = session.execute(text("""
        INSERT INTO integration.activity
               (student_id, subject_id, sync_job_id, lms_record_id, activity_type, action_count, occurred_at)
        SELECT student_id, subject_id, :job, lms_record_id, mapped_type, action_count, occurred_at
          FROM stg_matched WHERE kind = 'activity' AND final_reason IS NULL
        ON CONFLICT (lms_record_id) DO NOTHING"""), params).rowcount
    exams = session.execute(text(f"""
        INSERT INTO integration.exam_result
               (student_id, subject_id, sync_job_id, lms_record_id, exam_type, score, max_score, exam_date)
        SELECT student_id, subject_id, :job, lms_record_id, mapped_type, score, {MAX_SCORE}, occurred_at
          FROM stg_matched WHERE kind = 'exam' AND final_reason IS NULL
        ON CONFLICT (lms_record_id) DO NOTHING"""), params).rowcount

    session.execute(text("DROP TABLE stg_matched, stg_lms_record"))
    loaded = activities + exams
    logger.info("sync_job %s: получено %s, новых %s (activity %s, exam_result %s), "
                "дублей пропущено %s, отбраковано %s", sync_job_id, received, loaded, activities,
                exams, received - loaded - rejected, rejected)
    return loaded
