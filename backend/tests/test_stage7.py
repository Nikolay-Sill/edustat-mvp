"""FR-18, FR-21, FR-22. Приёмка на PostgreSQL и проверка настоящего XLSX."""

from datetime import UTC, datetime, timedelta
from io import BytesIO
from time import perf_counter
from uuid import UUID

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete, select, text

from app.academic.models import StaffSubject, Student, StudyGroup, Subject
from app.analytics.models import Prediction
from app.core.config import get_settings
from app.integration.models import Activity, ExamResult, SyncJob
from app.main import app
from app.reporting import service
from app.reporting.models import Job
from tests.test_contract import API, assert_matches, response_schema

REPORTS = API + "/reports"
ORDER = {"report_type": "RISK_SUMMARY", "format": "XLSX"}


def test_search(db, teacher_client, dean_client, admin_client):
    """FR-22, FR-24: поиск без учёта регистра после ограничения по группам, до пагинации."""
    url = API + "/students"
    student = db.scalar(select(Student).filter_by(email="student017@edu.example.ru"))
    for query in [student.full_name.swapcase(), "ENT017@EDU"]:
        page = teacher_client.get(url, params={"search": query}).json()
        assert student.student_id in [r["student_id"] for r in page["items"]]
    for query in ["ab", " a "]:
        assert teacher_client.get(url, params={"search": query}).status_code == 400
    assert not teacher_client.get(url, params={"search": "%%%"}).json()["items"]
    assert not teacher_client.get(url, params={"search": "student001"}).json()["items"]
    assert dean_client.get(url, params={"search": "student001"}).json()["total_elements"] == 1
    assert admin_client.get(url + "?search=student").status_code == 403
    params = {"search": "student", "size": 2, "page": 2, "group_id": student.group_id}
    page = teacher_client.get(url, params=params).json()
    assert page["total_elements"] == 7 and len(page["items"]) == 2


def test_card(teacher_client, dean_client, objects):
    """FR-14, FR-16, FR-24: переходы при открытии из уведомления определяет сервер."""
    _, case = objects
    url = f"{API}/risk-cases/{case.risk_case_id}"
    assert dean_client.get(url).status_code == 403
    body = teacher_client.get(url).json()
    assert_matches(body, response_schema("/risk-cases/{risk_case_id}", "200"))
    assert set(body["allowed_transitions"]) == {"IN_PROGRESS", "FALSE_POSITIVE"}
    assert teacher_client.patch(url, json={"status": "IN_PROGRESS"}).status_code == 200
    teacher_client.patch(url, json={"status": "ESCALATED", "comment": "Помощь"})
    assert not teacher_client.get(url).json()["allowed_transitions"]
    assert dean_client.get(url).json()["allowed_transitions"] == ["RESOLVED"]


def test_weekly_metrics(teacher_client, dean_client, db, objects):
    """FR-18, FR-21: срез, нулевые недели, дисциплины, среднее с учётом неактивных."""
    group, case = objects
    day = datetime.combine(get_settings().simulation_date, datetime.min.time(), UTC)
    job = SyncJob(lms_source="demo", status="SUCCESS")
    db.add(job)
    db.flush()
    other = db.scalar(select(Subject.subject_id).where(Subject.subject_id != case.subject_id))
    for i, (subject, offset, count) in enumerate([(case.subject_id, 0, 14), (other, 0, 70),
                                                 (case.subject_id, 1, 21), (case.subject_id, -7, 7)]):
        params = dict(student_id=case.student_id, subject_id=subject, sync_job_id=job.sync_job_id,
                      lms_record_id=str(i))
        when = day + timedelta(days=offset)
        db.add(Activity(**params, occurred_at=when, action_count=count, activity_type="LOGIN"))
        db.add(ExamResult(**params, exam_date=when, score=count, max_score=100, exam_type="TEST"))
    db.flush()
    url = f"{API}/groups/{group}/metrics"
    weeks = teacher_client.get(url).json()["weekly_metrics"]
    assert len(weeks) == 8
    assert weeks[-1]["avg_actions_per_student"] == 2 and weeks[-1]["avg_score_pct"] == 14
    assert weeks[-2]["avg_score_pct"] == 7 and weeks[-3]["avg_actions_per_student"] == 0
    assert "avg_score_pct" not in weeks[0]
    assert dean_client.get(url).json()["weekly_metrics"][-1]["avg_actions_per_student"] == 12
    assert dean_client.get(url, params={"subject_id": other}).json()["weekly_metrics"][-1][
        "avg_score_pct"] == 70
    order = dict(ORDER, report_type="GROUP_PERFORMANCE", filters={"group_ids": [group]})
    location = teacher_client.post(REPORTS, json=order).headers["location"]
    sheet = load_workbook(BytesIO(teacher_client.get(location + "/file").content))["Успеваемость"]
    assert list(sheet.values)[-1][-2:] == (14, 2)
    db.add(StudyGroup(group_name="Пустая", course=1, specialization="Тест"))
    db.flush()
    empty = db.scalar(select(StudyGroup.group_id).filter_by(group_name="Пустая"))
    result = dean_client.get(f"{API}/groups/{empty}/metrics").json()
    assert result["students_total"] == 0
    assert all(row["avg_actions_per_student"] == 0 for row in result["weekly_metrics"])


def test_accepted_before_generation(dean_client, monkeypatch):
    """FR-21, US-03.1: ASGI отправляет тело ответа до начала фоновой работы."""
    events = []

    async def observe(scope, receive, send):
        async def record(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                events.append("ответ")
        await app(scope, receive, record)

    monkeypatch.setattr(service, "generate", lambda *_: events.append("генерация"))
    client = TestClient(observe, headers=dean_client.headers)
    response = client.post(REPORTS, json=ORDER)
    assert response.status_code == 202
    assert response.json()["status"] == "QUEUED"
    assert response.headers["location"] == REPORTS + "/" + response.json()["report_id"]
    assert events == ["ответ", "генерация"]
    assert client.get(response.headers["location"] + "/file").status_code == 409


def test_faculty_report(dean_client, seeded, db):
    """FR-21, US-03.2, NFR-04: 5 000 студентов, готовность и уведомление за 60 секунд."""
    db.execute(text("""
        INSERT INTO academic.student (group_id, full_name, email, lms_external_id)
        SELECT g.id, 'Студент ' || i, i || '@test.local', 'test-' || i FROM generate_series(1,5000) i
        JOIN (SELECT group_id id, row_number() over () n FROM academic.study_group) g ON g.n=1+(i%4)
    """))
    db.execute(text("""
        INSERT INTO analytics.model_version (algorithm, version, roc_auc) VALUES ('demo', '1', 0.9)
    """))
    db.execute(text("""
        INSERT INTO analytics.prediction
            (student_id, subject_id, model_version_id, risk_level, risk_probability)
        SELECT student_id, (SELECT min(subject_id) FROM academic.subject),
            (SELECT min(model_version_id) FROM analytics.model_version), 'HIGH', 0.9
        FROM academic.student WHERE lms_external_id LIKE 'test-%'
    """))
    db.execute(text("""
        INSERT INTO analytics.prediction_factor (prediction_id, rank, factor, value, unit)
        SELECT prediction_id, i, 'actions_' || i, i, 'count'
        FROM analytics.prediction CROSS JOIN generate_series(1,3) i
    """))
    start = perf_counter()
    response = dean_client.post(REPORTS, json=ORDER)
    location = response.headers["location"]
    status = dean_client.get(location).json()
    assert_matches(status, response_schema("/reports/{report_id}", "200"))
    assert status["status"] == "READY"
    notices = dean_client.get(API + "/notifications").json()["items"]
    elapsed = perf_counter() - start
    print(f"US-03: 5000 студентов, {elapsed:.2f} с")
    assert elapsed <= 60
    assert [(n["type"], n["link"]) for n in notices] == [("REPORT_READY", location.removeprefix(API))]
    book = load_workbook(BytesIO(dean_client.get(location + "/file").content), read_only=True)
    assert book["Студенты"].max_row == 5001
    assert dict(book["Сводка"].values)["HIGH"] == 5000
    assert "actions_3" in book["Студенты"]["F2"].value


def test_retention(teacher_client, dean_client, db, objects, monkeypatch):
    """FR-21, US-03.3: ссылка на 15 минут, хранение 7 суток от готовности, очистка."""
    response = teacher_client.post(REPORTS, json=ORDER)
    uid = UUID(response.json()["report_id"])
    path = service.file_path(uid)
    url = response.headers["location"]
    job = db.get(Job, uid)
    assert job.expires_at == job.ready_at + timedelta(days=7)
    assert dean_client.get(url).status_code == dean_client.get(url + "/file").status_code == 403
    redirect = teacher_client.get(url + "/file", follow_redirects=False)
    assert redirect.status_code == 302
    ticket = redirect.headers["location"]
    assert teacher_client.get(ticket).status_code == 200
    assert dean_client.get(ticket).status_code == 403
    monkeypatch.setattr(service, "now", lambda: job.ready_at + timedelta(minutes=16))
    assert teacher_client.get(ticket).status_code == 403
    monkeypatch.setattr(service, "now", lambda: job.expires_at - timedelta(seconds=2))
    assert teacher_client.get(url + "/file").status_code == 200
    monkeypatch.setattr(service, "now", lambda: job.expires_at)
    assert teacher_client.get(url + "/file").status_code == 404
    service.cleanup(db)
    assert not path.exists()


def test_filters_and_access(teacher_client, dean_client, db, objects):
    """FR-21, FR-24: валидация, область выгрузки и отзыв закрепления."""
    _, case = objects
    assert dean_client.post(REPORTS, json=dict(ORDER, format="PDF")).status_code == 400
    bad = dict(ORDER, filters={"date_from": "2026-02-01", "date_to": "2026-01-01"})
    assert dean_client.post(REPORTS, json=bad).status_code == 400
    bad = dict(ORDER, filters={"group_ids": [99999]})
    assert teacher_client.post(REPORTS, json=bad).status_code == 403
    url = teacher_client.post(REPORTS, json=ORDER).headers["location"]
    db.execute(delete(StaffSubject).where(StaffSubject.staff_id == case.staff_id))
    assert teacher_client.get(url + "/file").status_code == 403


def test_report_rows(teacher_client, dean_client, db, objects):
    """FR-21, FR-24: другие пары исключены, берётся последний прогноз внутри периода."""
    group, case = objects
    original = db.get(Prediction, case.prediction_id)
    other_subject = db.scalar(select(Subject.subject_id).where(Subject.subject_id != case.subject_id))
    foreign = db.scalar(select(Student.student_id).filter_by(email="student001@edu.example.ru"))
    for student, subject in [(case.student_id, case.subject_id), (case.student_id, other_subject),
                             (foreign, case.subject_id)]:
        db.add(Prediction(student_id=student, subject_id=subject, model_version_id=original.model_version_id,
                          risk_level="LOW", risk_probability=0.1, created_at=original.created_at
                          + timedelta(days=1)))
    db.flush()

    def rows(client, **filters):
        url = client.post(REPORTS, json=dict(ORDER, filters=filters)).headers["location"]
        book = load_workbook(BytesIO(client.get(url + "/file").content), read_only=True)
        return list(book["Студенты"].values)[1:]

    assert [r[4] for r in rows(teacher_client)] == ["LOW"]
    assert len(rows(dean_client)) == 3
    assert len(rows(dean_client, group_ids=[group])) == 2
    day = original.created_at.astimezone(UTC).date().isoformat()
    result = rows(teacher_client, subject_ids=[case.subject_id], date_from=day, date_to=day)
    assert [r[4] for r in result] == ["HIGH"]


def test_failure(teacher_client, db, monkeypatch):
    """FR-21: сбой записи и перезапуск не оставляют вечных задач или ложных уведомлений."""
    def fail(*args):
        raise OSError("Сбой диска")

    monkeypatch.setattr(service, "write_excel", fail)
    url = teacher_client.post(REPORTS, json=ORDER).headers["location"]
    assert teacher_client.get(url).json()["status"] == "FAILED"
    assert not teacher_client.get(API + "/notifications").json()["items"]
    monkeypatch.setattr(service, "generate", lambda *_: None)
    url = teacher_client.post(REPORTS, json=ORDER).headers["location"]
    service.cleanup(db, startup=True)
    db.flush()
    assert teacher_client.get(url).json()["status"] == "FAILED"
