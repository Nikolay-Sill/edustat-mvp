"""Этап 2: загрузка данных из «LMS» (FR-01, FR-02, FR-03).

Набор tests/fixtures/oulad_mini — синтетический, в формате data/interim. Курс DDD-2014J
начинается 2026-09-01 (день 0). Что в нём проверяется:
- клики дней -3, 5, 5, 12 — нормальная активность; день 25 — «из будущего» при дате симуляции = день 20;
- день 15, тип hologram — UNKNOWN_ACTIVITY_TYPE; день 18, студент 9999 — UNKNOWN_STUDENT;
- курс ZZZ-2014J есть в LMS, но не сопоставлен дисциплине — UNKNOWN_COURSE;
- оценки: 75 (норма), пустой балл (MISSING_SCORE), 120 (INVALID_SCORE), день 30 — «из будущего»;
- план контроля (V4): TMA со сроком день 10 загружается всегда, экзамен без срока в план не попадает.
При дате симуляции = день 20 загружается 9 записей (1 assessment + 7 activity + 1 exam_result),
отбраковывается 5.
"""

import csv
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest
import yaml
from openapi_schema_validator import OAS30Validator
from sqlalchemy import func, select, update

from app.core.db import get_session_factory
from app.integration import service
from app.integration.connectors.base import LmsRecord
from app.integration.connectors.oulad import (
    OuladConnector,
    assessment_record_id,
    course_day_to_datetime,
    vle_record_id,
)
from app.integration.mapping import clean
from app.integration.models import Activity, Assessment, ExamResult, SyncError, SyncJob
from app.integration.router import get_connector, get_simulation_date
from app.main import app
from scripts.import_contingent import import_contingent
from scripts.prepare_oulad import prepare
from tests.conftest import OPENAPI_PATH

API = "/api/v1"
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "oulad_mini"
PRESENTATIONS = ["DDD-2014J", "ZZZ-2014J"]
STARTS = {"2014J": date(2026, 9, 1)}
COURSE_START = date(2026, 9, 1)


def day(n: int) -> date:
    return COURSE_START + timedelta(days=n)


@pytest.fixture
def lms(admin_client, db):
    """Контингент из мини-набора + подмена коннектора, даты симуляции и фоновой сессии."""
    import_contingent(db, FIXTURE_DIR, PRESENTATIONS, date(2026, 11, 30))
    state = {"simulation_date": day(20), "connector": OuladConnector(FIXTURE_DIR, PRESENTATIONS, STARTS)}
    app.dependency_overrides[get_connector] = lambda: state["connector"]
    app.dependency_overrides[get_simulation_date] = lambda: state["simulation_date"]
    # Фоновая задача должна работать в транзакции теста, а не открывать соединение с рабочей базой
    app.dependency_overrides[get_session_factory] = lambda: (lambda: nullcontext(db))
    return state


def sync(admin_client, **body) -> dict:
    """POST /sync-jobs; TestClient выполняет фоновую задачу до возврата из post()."""
    response = admin_client.post(f"{API}/sync-jobs", json={"lms_source": "oulad", **body})
    assert response.status_code == 202, response.text
    return response.json()


def job(db, sync_job_id: int) -> SyncJob:
    db.expire_all()
    return db.get(SyncJob, sync_job_id)


def count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


# --- Перевод дат и ключи записей ---------------------------------------------------------------

def test_course_day_converted_to_real_date():
    """FR-01: день курса OULAD = дата начала презентации из конфига + номер дня (и до начала курса)."""
    assert course_day_to_datetime("DDD-2014J", 0, STARTS) == datetime(2026, 9, 1, tzinfo=UTC)
    assert course_day_to_datetime("DDD-2014J", 90, STARTS) == datetime(2026, 11, 30, tzinfo=UTC)
    assert course_day_to_datetime("DDD-2014J", -25, STARTS) == datetime(2026, 8, 7, tzinfo=UTC)


def test_lms_record_id_is_deterministic_and_fits_column():
    """FR-03: ключ записи строится из её полей — повторное чтение даёт тот же lms_record_id."""
    first = vle_record_id("DDD-2014J", "2698588", "883095", -25)
    assert first == vle_record_id("DDD-2014J", "2698588", "883095", -25)
    assert first != vle_record_id("DDD-2014J", "2698588", "883095", -24)
    assert len(first) <= 50 and len(assessment_record_id("37443", "2698588")) <= 50


@pytest.mark.parametrize(("kind", "lms_type", "score", "expected"), [
    ("activity", "homepage", None, ("LOGIN", None)),
    ("activity", "quiz", None, ("TEST_ATTEMPT", None)),
    ("activity", "forumng", None, ("FORUM_POST", None)),
    ("activity", "oucontent", None, ("VIEW_MATERIAL", None)),
    ("activity", "submission", None, ("ASSIGNMENT_SUBMIT", None)),
    ("activity", "hologram", None, (None, "UNKNOWN_ACTIVITY_TYPE")),
    ("exam", "TMA", "75", ("CONTROL_WORK", None)),
    ("exam", "CMA", "100", ("TEST", None)),
    ("exam", "Exam", "0", ("EXAM", None)),
    ("exam", "TMA", None, (None, "MISSING_SCORE")),
    ("exam", "TMA", "120", (None, "INVALID_SCORE")),
    ("exam", "TMA", "-1", (None, "INVALID_SCORE")),
    ("exam", "TMA", "abc", (None, "INVALID_SCORE")),
    ("exam", "TMA", "NaN", (None, "INVALID_SCORE")),
])
def test_clean_maps_types_and_rejects_bad_values(kind, lms_type, score, expected):
    """FR-03: типы LMS сводятся к значениям спецификации, ошибочные записи получают причину."""
    record = LmsRecord(kind=kind, lms_record_id="x", student_external_id="1", course_id="DDD-2014J",
                       occurred_at=datetime(2026, 9, 1, tzinfo=UTC), lms_type=lms_type, score=score)
    cleaned = clean(record)
    assert (cleaned.mapped_type, cleaned.reason) == expected


def test_prepare_sums_repeated_vle_keys(tmp_path):
    """FR-03: повторы «студент + материал + день» в studentVle суммируются в одну запись."""
    raw = tmp_path / "raw"
    raw.mkdir()

    def write(name, header, rows):
        with open(raw / name, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows([header, *rows])

    pres = ["code_module", "code_presentation"]
    write("courses.csv", [*pres, "module_presentation_length"],
          [["DDD", "2014J", "262"], ["FFF", "2014J", "269"]])
    write("studentInfo.csv", [*pres, "id_student", "gender", "region", "highest_education", "imd_band",
                              "age_band", "num_of_prev_attempts", "studied_credits", "disability",
                              "final_result"],
          [["DDD", "2014J", "1", "M", "", "", "", "0-35", "0", "60", "N", "Pass"]])
    write("studentRegistration.csv", [*pres, "id_student", "date_registration", "date_unregistration"],
          [["DDD", "2014J", "1", "-5", ""]])
    write("assessments.csv", [*pres, "id_assessment", "assessment_type", "date", "weight"],
          [["DDD", "2014J", "7", "TMA", "20", "10"]])
    write("studentAssessment.csv", ["id_assessment", "id_student", "date_submitted", "is_banked", "score"],
          [["7", "1", "19", "0", "80"]])
    write("vle.csv", ["id_site", *pres, "activity_type", "week_from", "week_to"],
          [["500", "DDD", "2014J", "homepage", "", ""]])
    write("studentVle.csv", [*pres, "id_student", "id_site", "date", "sum_click"],
          [["DDD", "2014J", "1", "500", "3", "4"], ["DDD", "2014J", "1", "500", "3", "1"],
           ["DDD", "2014J", "1", "500", "4", "2"], ["FFF", "2014J", "1", "500", "3", "9"]])

    stats = prepare(raw, tmp_path / "out", ["DDD-2014J"])

    with open(tmp_path / "out" / "vle_daily.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert stats["studentVle (сырых строк)"] == 3  # строка FFF отфильтрована
    assert [(r["date"], r["activity_type"], r["sum_click"]) for r in rows] == [
        ("3", "homepage", "5"), ("4", "homepage", "2")]


# --- POST /sync-jobs и загрузка ----------------------------------------------------------------

def test_start_sync_returns_202_running_then_success(admin_client, db, lms):
    """FR-02: ручной запуск отвечает 202 с заданием RUNNING, загрузка завершается SUCCESS."""
    body = sync(admin_client)

    assert body["status"] == "RUNNING" and body["lms_source"] == "oulad"
    assert "records_loaded" not in body and "finished_at" not in body
    done = job(db, body["sync_job_id"])
    assert done.status == "SUCCESS" and done.records_loaded == 9 and done.finished_at is not None
    assert (count(db, Assessment), count(db, Activity), count(db, ExamResult)) == (1, 7, 1)


def test_loaded_records_are_mapped_to_contingent(admin_client, db, lms):
    """FR-01, FR-03: записи сопоставлены со студентом и дисциплиной, даты и типы переведены."""
    sync(admin_client)

    login = db.scalars(select(Activity).where(Activity.lms_record_id == "vle:DDD-2014J:1001:500:-3")).one()
    assert login.activity_type == "LOGIN" and login.action_count == 2 and login.duration_sec is None
    assert login.occurred_at == datetime(2026, 8, 29, tzinfo=UTC)
    exam = db.scalars(select(ExamResult)).one()
    assert (exam.exam_type, exam.score, exam.max_score) == ("CONTROL_WORK", Decimal(75), Decimal(100))
    assert exam.exam_date == datetime.combine(day(9), datetime.min.time(), tzinfo=UTC)


def test_assessment_plan_is_loaded_and_linked_to_results(admin_client, db, lms):
    """FR-06, FR-01: план контроля загружается из LMS (V4), результат ссылается на задание плана."""
    sync(admin_client)

    plan = db.scalars(select(Assessment)).one()
    assert (plan.lms_assessment_id, plan.assessment_type, plan.weight) == ("1", "CONTROL_WORK", Decimal(20))
    assert plan.due_at == datetime.combine(day(10), datetime.min.time(), tzinfo=UTC)
    assert db.scalars(select(ExamResult)).one().assessment_id == plan.assessment_id


def test_resync_links_results_loaded_before_plan(admin_client, db, lms):
    """FR-06, FR-03: результат, загруженный раньше плана (до V4), связывается с заданием
    при повторной полной синхронизации; новых записей при этом не появляется."""
    sync(admin_client)
    db.execute(update(ExamResult).values(assessment_id=None))  # как данные, загруженные до V4
    again = sync(admin_client, updated_from="2026-01-01T00:00:00Z")

    assert job(db, again["sync_job_id"]).records_loaded == 0
    db.expire_all()
    plan = db.scalars(select(Assessment)).one()
    assert db.scalars(select(ExamResult)).one().assessment_id == plan.assessment_id


def test_repeated_sync_does_not_create_duplicates(admin_client, db, lms):
    """FR-03: повторная синхронизация за тот же период не создаёт дублей (критерий этапа 2)."""
    first = sync(admin_client, updated_from="2026-01-01T00:00:00Z")
    second = sync(admin_client, updated_from="2026-01-01T00:00:00Z")

    assert job(db, first["sync_job_id"]).records_loaded == 9
    assert job(db, second["sync_job_id"]).records_loaded == 0
    assert (count(db, Assessment), count(db, Activity), count(db, ExamResult)) == (1, 7, 1)


def test_incremental_sync_loads_only_new_days(admin_client, db, lms):
    """FR-01: сдвиг даты симуляции догружает только новые дни, без updated_from — от последней записи."""
    lms["simulation_date"] = day(10)
    first = sync(admin_client)
    lms["simulation_date"] = day(20)
    second = sync(admin_client)

    # план (задание со сроком день 10) + дни -3, 5, 5 + сдача и оценка дня 9
    assert job(db, first["sync_job_id"]).records_loaded == 6
    assert job(db, second["sync_job_id"]).records_loaded == 3  # сдачи дней 11, 19 и тест дня 12
    latest = db.scalar(select(func.max(Activity.occurred_at)))
    assert latest.date() == day(19)  # день 25 ещё «в будущем»


def test_rejected_records_go_to_sync_error(admin_client, db, lms):
    """FR-03: ошибочные записи не загружаются, а попадают в журнал с причиной и исходными данными."""
    body = sync(admin_client)

    errors = db.scalars(select(SyncError).where(SyncError.sync_job_id == body["sync_job_id"])).all()
    assert sorted(e.reason for e in errors) == [
        "INVALID_SCORE", "MISSING_SCORE", "UNKNOWN_ACTIVITY_TYPE", "UNKNOWN_COURSE", "UNKNOWN_STUDENT"]
    unknown = next(e for e in errors if e.reason == "UNKNOWN_STUDENT")
    assert unknown.payload["student_external_id"] == "9999"


def test_failed_sync_is_logged_without_partial_data(admin_client, dean_client, db, lms):
    """FR-02, FR-04: при сбое коннектора задание FAILED с текстом ошибки, загрузка откатывается."""
    class Broken:
        def fetch(self, updated_from, until):
            yield from OuladConnector(FIXTURE_DIR, PRESENTATIONS, STARTS).fetch(updated_from, until)
            raise ConnectionError("LMS недоступна")

    lms["connector"] = Broken()
    body = sync(admin_client)

    failed = job(db, body["sync_job_id"])
    assert failed.status == "FAILED" and "LMS недоступна" in failed.error_message
    assert failed.records_loaded is None and failed.finished_at is not None
    notice, = admin_client.get(f"{API}/notifications").json()["items"]
    assert notice["type"] == "SYNC_FAILED" and notice["link"] == "/admin/history"
    assert f"№{failed.sync_job_id}" in notice["body"] and "OULAD" in notice["body"]
    assert not dean_client.get(f"{API}/notifications").json()["items"]
    assert count(db, Activity) == 0


def test_second_start_while_running_returns_409(admin_client, db, lms):
    """FR-02: пока синхронизация по источнику выполняется, новый запуск — 409 в формате RFC 7807."""
    db.add(SyncJob(lms_source="oulad", status="RUNNING"))
    db.commit()

    response = admin_client.post(f"{API}/sync-jobs", json={"lms_source": "oulad"})

    assert response.status_code == 409
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["status"] == 409 and "уже выполняется" in response.json()["detail"]


def test_stale_running_job_does_not_block_new_sync(admin_client, db, lms):
    """FR-02, FR-04: «зависшее» задание (сервер перезапустили во время загрузки) помечается FAILED."""
    stale = SyncJob(lms_source="oulad", status="RUNNING",
                    started_at=datetime.now(UTC) - service.STALE_AFTER - timedelta(minutes=1))
    db.add(stale)
    db.commit()

    body = sync(admin_client)

    assert job(db, stale.sync_job_id).status == "FAILED"
    alerts = admin_client.get(f"{API}/notifications").json()["items"]
    failed, = [n for n in alerts if n["type"] == "SYNC_FAILED"]
    assert f"№{stale.sync_job_id}" in failed["body"] and "прервана" in failed["body"]
    # Позднее завершение старого процесса не должно отменять FAILED и дублировать уведомление.
    service.run_job(lambda: nullcontext(db), stale.sync_job_id, lms["connector"], None,
                    service.end_of_simulation_day(day(20)))
    assert job(db, stale.sync_job_id).status == "FAILED"
    alerts = admin_client.get(f"{API}/notifications").json()["items"]
    assert sum(n["type"] == "SYNC_FAILED" for n in alerts) == 1
    assert job(db, body["sync_job_id"]).status == "SUCCESS"


@pytest.mark.parametrize("payload", [
    {"lms_source": "moodle"}, {}, {"lms_source": "oulad", "updated_from": "вчера"}])
def test_invalid_start_request_returns_400(admin_client, lms, payload):
    """FR-02: неизвестный источник или неверное тело запроса — 400 в формате RFC 7807."""
    response = admin_client.post(f"{API}/sync-jobs", json=payload)

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/problem+json")


# --- GET /sync-jobs ----------------------------------------------------------------------------

def test_sync_journal_filters_by_status_and_paginates(admin_client, db, lms):
    """FR-02: журнал синхронизаций — новые сверху, фильтр по статусу, пагинация page/size."""
    ok = sync(admin_client)
    lms["connector"] = None  # следующий запуск упадёт: у None нет fetch
    failed = sync(admin_client)

    everything = admin_client.get(f"{API}/sync-jobs").json()
    assert [j["sync_job_id"] for j in everything["items"]] == [failed["sync_job_id"], ok["sync_job_id"]]
    assert everything["items"][1]["records_loaded"] == 9

    only_failed = admin_client.get(f"{API}/sync-jobs", params={"status": "FAILED"}).json()
    assert [j["sync_job_id"] for j in only_failed["items"]] == [failed["sync_job_id"]]
    assert only_failed["items"][0]["error_message"]

    page = admin_client.get(f"{API}/sync-jobs", params={"page": 2, "size": 1}).json()
    assert (page["total_elements"], page["total_pages"], len(page["items"])) == (2, 2, 1)
    assert admin_client.get(f"{API}/sync-jobs", params={"status": "DONE"}).status_code == 400


# --- Контракт ----------------------------------------------------------------------------------

@cache
def spec() -> dict:
    return yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))


def _inline_refs(node):
    if isinstance(node, dict):
        if "$ref" in node:
            target = spec()
            for part in node["$ref"].removeprefix("#/").split("/"):
                target = target[part]
            return _inline_refs(target)
        return {key: _inline_refs(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_inline_refs(item) for item in node]
    return node


def _schema(method: str, status: str) -> dict:
    response = _inline_refs(spec()["paths"]["/sync-jobs"][method]["responses"][status])
    return response["content"]["application/json"]["schema"]


def test_sync_operations_match_spec():
    """FR-02: пути и operationId /sync-jobs совпадают со спецификацией, тело POST — тоже."""
    ours = app.openapi()
    for method, operation_id in [("get", "listSyncJobs"), ("post", "startSyncJob")]:
        assert spec()["paths"]["/sync-jobs"][method]["operationId"] == operation_id
        assert ours["paths"][API + "/sync-jobs"][method]["operationId"] == operation_id
    assert "202" in ours["paths"][API + "/sync-jobs"]["post"]["responses"]
    assert "409" in ours["paths"][API + "/sync-jobs"]["post"]["responses"]
    request = spec()["paths"]["/sync-jobs"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    assert set(request["properties"]) == set(ours["components"]["schemas"]["SyncJobCreate"]["properties"])


def test_sync_responses_match_spec(admin_client, lms):
    """FR-02: ответы POST (202) и GET (200) соответствуют схемам SyncJob и PageMeta."""
    started = sync(admin_client)
    lms["connector"] = None
    sync(admin_client)  # FAILED — чтобы проверить и error_message

    OAS30Validator(_schema("post", "202")).validate(started)
    journal = admin_client.get(f"{API}/sync-jobs").json()
    assert {j["status"] for j in journal["items"]} == {"SUCCESS", "FAILED"}
    OAS30Validator(_schema("get", "200")).validate(journal)


def test_import_contingent_is_idempotent(db):
    """FR-05, FR-03: контингент из OULAD создаётся один раз; курс без дисциплины не импортируется."""
    first = import_contingent(db, FIXTURE_DIR, PRESENTATIONS, date(2026, 11, 30))
    second = import_contingent(db, FIXTURE_DIR, PRESENTATIONS, date(2026, 11, 30))

    assert first["student"] == 2 and all(n == 0 for n in second.values())
