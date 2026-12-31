"""FR-24. Эталон по таблице 3.3 задан независимо от реализации и OpenAPI."""

import pytest
from sqlalchemy import select

from app.academic.models import Staff, StaffSubject
from app.auth.access import AppUser
from app.main import app
from app.notifications.models import Notice
from tests.test_contract import API, assert_matches, spec

ACADEMIC = ("TEACHER", "DEAN_OFFICE")
ADMIN = ("ADMIN",)
ALL = (*ACADEMIC, "ADMIN")
MATRIX = {
    "GET /auth/me": ALL,
    "GET /groups": ALL,
    "GET /subjects": ALL,
    "GET /students": ACADEMIC,
    "GET /students/{student_id}": ACADEMIC,
    "GET /students/{student_id}/predictions": ACADEMIC,
    "GET /groups/{group_id}/metrics": ACADEMIC,
    "GET /risk-groups": ACADEMIC,
    "GET /risk-cases": ACADEMIC,
    "GET /risk-cases/{risk_case_id}": ACADEMIC,
    "POST /reports": ACADEMIC,
    "GET /reports/{report_id}": ACADEMIC,
    "GET /reports/{report_id}/file": ACADEMIC,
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
    report_body = {"report_type": "RISK_SUMMARY", "format": "XLSX"}
    report_id = "00000000-0000-0000-0000-000000000001"
    if "{report_id}" in path and role in ACADEMIC:
        report_id = client.post(API + "/reports", json=report_body).json()["report_id"]
    url = API + path.format(group_id=group, student_id=case.student_id, report_id=report_id,
                            risk_case_id=case.risk_case_id, notification_id=notice.notification_id)
    # Здесь проверяем приём запроса. Фоновая работа с LMS и моделью покрыта интеграционными тестами.
    monkeypatch.setattr("app.integration.service.run_job", lambda *args: None)
    monkeypatch.setattr("app.analytics.prediction.run_recalculation", lambda *args: None)
    bodies = {
        "/reports": report_body,
        "/sync-jobs": {"lms_source": "oulad"},
        "/predictions/recalculate": {},
        "/notifications/{notification_id}": {"is_read": True},
        "/risk-cases/{risk_case_id}": ({"status": "RESOLVED", "comment": "Пересдача"}
                                      if role == "DEAN_OFFICE" else {"status": "IN_PROGRESS"}),
    }
    response = client.request(method, url, follow_redirects=False,
                              json=bodies[path] if method != "GET" else None)
    if role not in MATRIX[route]:
        assert_forbidden(response)
        return
    success = {"POST": 202, "PATCH": 204 if "notifications" in path else 200, "GET": 200}
    assert response.status_code == (302 if path.endswith("/file") else success[method]), response.text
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
