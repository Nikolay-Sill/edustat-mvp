"""FR-24. Эталон по таблице 3.3 задан независимо от реализации и OpenAPI."""

import pytest
from sqlalchemy import select

from app.academic.models import Staff, StaffSubject, Student
from app.analytics.models import ModelVersion, Prediction
from app.auth.access import AppUser
from app.main import app
from app.notifications.models import Notice
from app.risk_cases.models import Case
from tests.test_contract import API, assert_matches, spec

ACADEMIC = ("TEACHER", "DEAN_OFFICE")
ADMIN = ("ADMIN",)
ALL = (*ACADEMIC, "ADMIN")
MATRIX = {
    "GET /groups": ALL,
    "GET /subjects": ALL,
    "GET /students": ACADEMIC,
    "GET /students/{student_id}": ACADEMIC,
    "GET /students/{student_id}/predictions": ACADEMIC,
    "GET /groups/{group_id}/metrics": ACADEMIC,
    "GET /risk-groups": ACADEMIC,
    "GET /risk-cases": ACADEMIC,
    "PATCH /risk-cases/{risk_case_id}": ACADEMIC,
    "GET /sync-jobs": ADMIN,
    "POST /sync-jobs": ADMIN,
    "POST /predictions/recalculate": ADMIN,
    "GET /notifications": ALL,
    "PATCH /notifications/{notification_id}": ALL,
}
PLANNED = {
    "GET /students/{student_id}/activities": ACADEMIC,
    "GET /students/{student_id}/exam-results": ACADEMIC,
    "POST /reports": ACADEMIC,
    "GET /reports/{report_id}": ACADEMIC,
    "GET /reports/{report_id}/file": ACADEMIC,
}


def operations(schema, prefix=""):
    return {f"{method.upper()} {path.removeprefix(prefix)}": op
            for path, methods in schema["paths"].items() for method, op in methods.items()}


def test_contract_roles():
    """FR-24: все операции, включая запланированные, имеют явную политику доступа."""
    contract = operations(spec())
    swagger = operations(app.openapi(), API)
    expected = MATRIX | {"POST /auth/login": ()}
    assert set(swagger) == set(expected)
    assert set(contract) == set(expected) | set(PLANNED)
    for route, roles in (expected | PLANNED).items():
        for mapping, schema in [(contract, spec()), (swagger, app.openapi())]:
            if route not in mapping:
                continue
            op = mapping[route]
            assert op["operationId"] == contract[route]["operationId"]
            assert set(op["x-roles"]) == set(roles), route
            security = op.get("security", schema.get("security", []))
            assert security == ([{"bearerAuth": []}] if roles else []), route
            assert "401" in op["responses"]
            if roles and roles != ALL:
                assert "403" in op["responses"], route


@pytest.fixture
def objects(db, seeded):
    teacher, group, subject, student = db.execute(
        select(Staff.staff_id, StaffSubject.group_id, StaffSubject.subject_id, Student.student_id)
        .join(StaffSubject, StaffSubject.staff_id == Staff.staff_id)
        .join(Student, Student.group_id == StaffSubject.group_id)
        .where(Staff.email == "smirnov@edu.example.ru").limit(1)).one()
    model = ModelVersion(algorithm="demo", version="1", roc_auc=0.85)
    db.add(model)
    db.flush()
    prediction = Prediction(student_id=student, subject_id=subject, model_version_id=model.model_version_id,
                            risk_level="HIGH", risk_probability=0.9)
    db.add(prediction)
    db.flush()
    case = Case(prediction_id=prediction.prediction_id, staff_id=teacher, student_id=student,
                subject_id=subject, status="NEW")
    db.add(case)
    db.flush()
    return group, case


def assert_forbidden(response):
    assert response.status_code == 403
    assert response.headers["content-type"] == "application/problem+json"
    assert_matches(response.json(), spec()["components"]["schemas"]["Problem"])
    assert response.json()["status"] == 403
    assert response.json()["trace_id"] == response.headers["X-Trace-Id"]


@pytest.mark.parametrize("route", MATRIX)
@pytest.mark.parametrize(("role", "fixture"), [
    ("TEACHER", "teacher_client"), ("DEAN_OFFICE", "dean_client"), ("ADMIN", "admin_client")])
def test_role_access(route, role, fixture, request, objects, db, monkeypatch):
    """FR-24: проверяем роль на допустимом запросе к существующему объекту."""
    client = request.getfixturevalue(fixture)
    group, case = objects
    if role == "DEAN_OFFICE":
        case.status, case.comment = "ESCALATED", "Нужна помощь"
    recipient = db.scalar(select(AppUser.staff_id).filter_by(login=f"test-{role}"))
    notice = Notice(staff_id=recipient, type="SYNC_FAILED", title="Тест")
    db.add(notice)
    db.flush()
    method, path = route.split()
    url = API + path.format(group_id=group, student_id=case.student_id,
                            risk_case_id=case.risk_case_id, notification_id=notice.notification_id)
    # Здесь проверяем приём запроса. Фоновая работа с LMS и моделью покрыта интеграционными тестами.
    monkeypatch.setattr("app.integration.service.run_job", lambda *args: None)
    monkeypatch.setattr("app.analytics.prediction.run_recalculation", lambda *args: None)
    bodies = {
        "/sync-jobs": {"lms_source": "oulad"},
        "/predictions/recalculate": {},
        "/notifications/{notification_id}": {"is_read": True},
        "/risk-cases/{risk_case_id}": ({"status": "RESOLVED", "comment": "Пересдача"}
                                      if role == "DEAN_OFFICE" else {"status": "IN_PROGRESS"}),
    }
    response = client.request(method, url, json=bodies[path] if method != "GET" else None)
    if role not in MATRIX[route]:
        assert_forbidden(response)
        return
    success = {"POST": 202, "PATCH": 204 if "notifications" in path else 200, "GET": 200}
    assert response.status_code == success[method], response.text
    if path == "/risk-groups":
        assert response.json()["items"][0]["risk_case_id"] == case.risk_case_id
    if path == "/risk-cases":
        assert response.json()["items"][0]["risk_case_id"] == case.risk_case_id
    if path == "/notifications":
        assert [n["notification_id"] for n in response.json()["items"]] == [notice.notification_id]


def test_admin_denied_before_lookup(admin_client):
    """FR-24: отсутствующий объект также даёт 403, без раскрытия его существования."""
    for path in ["/students/999999", "/students/999999/predictions", "/groups/999999/metrics"]:
        assert_forbidden(admin_client.get(API + path))
    assert_forbidden(admin_client.patch(API + "/risk-cases/999999", json={"status": "IN_PROGRESS"}))


def test_same_group_other_teacher(teacher_client, db, objects):
    """FR-24: доступ к прогнозу не открывает чужой случай и уведомление."""
    _, case = objects
    other = db.scalar(select(Staff.staff_id).filter_by(email="petrova@edu.example.ru"))
    db.add(StaffSubject(staff_id=other, subject_id=case.subject_id, group_id=objects[0]))
    case.staff_id = other
    notice = Notice(staff_id=other, type="RISK_DETECTED", title="Тест")
    db.add(notice)
    db.flush()
    assert not teacher_client.get(API + "/risk-groups").json()["items"][0].get("risk_case_id")
    assert not teacher_client.get(API + "/risk-cases").json()["items"]
    assert_forbidden(teacher_client.patch(f"{API}/risk-cases/{case.risk_case_id}",
                                         json={"status": "IN_PROGRESS"}))
    assert not teacher_client.get(API + "/notifications").json()["items"]
    url = f"{API}/notifications/{notice.notification_id}"
    assert teacher_client.patch(url, json={"is_read": True}).status_code == 404
