"""Аудит 16.12: запись календаря и причин отсутствий, вход через SSO."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.auth_deps import get_current_user, require_admin
from app.database import get_db
from app.main import app
from app.models import BacklogItem, PlanningScenario
from app.models.app_setting import AppSetting
from app.services.event_bus import get_event_bus


@pytest.fixture
def bus():
    return AsyncMock()


@pytest.fixture
def client(testclient_db_session, bus):
    app.dependency_overrides[get_db] = lambda: testclient_db_session
    app.dependency_overrides[get_event_bus] = lambda: bus
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_event_bus, None)


def _not_admin():
    raise HTTPException(status_code=403, detail="Только администратор")


def test_calendar_write_admin_only_and_publishes(client, bus):
    body = {"date": "2026-05-04", "is_workday": False, "kind": "holiday"}
    assert client.put("/api/v1/production-calendar", json=body).status_code == 200
    bus.publish.assert_awaited_with({"type": "entity_changed", "entities": ["capacity"]})

    previous = app.dependency_overrides[require_admin]
    app.dependency_overrides[require_admin] = _not_admin
    try:
        assert client.put("/api/v1/production-calendar", json=body).status_code == 403
        assert client.post("/api/v1/capacity/absence-reasons", json={"label": "x"}).status_code == 403
        # Чтение остаётся открытым.
        assert client.get("/api/v1/production-calendar", params={"year": 2026}).status_code == 200
    finally:
        app.dependency_overrides[require_admin] = previous


def test_sso_connection_locked_while_password_off(client, testclient_db_session):
    db = testclient_db_session
    for key, value in (
        ("sso_enabled", "true"), ("sso_issuer", "https://kc.example/realms/r"), ("sso_client_id", "app"),
        ("sso_client_secret", "s"), ("sso_redirect_uri", "https://svc/cb"), ("sso_password_login_off", "true"),
    ):
        db.add(AppSetting(key=key, value=value))
    db.commit()

    r = client.put("/api/v1/settings/sso", json={"client_id": "broken"})
    assert r.status_code == 409
    assert "вход по паролю" in r.json()["detail"]
    # Те же значения и возврат пароля — разрешены.
    assert client.put("/api/v1/settings/sso", json={"client_id": "app"}).status_code == 200
    assert client.put("/api/v1/settings/sso", json={"password_login_off": False}).status_code == 200
    assert client.put("/api/v1/settings/sso", json={"client_id": "other"}).status_code == 200


def test_sso_new_issuer_needs_secret(client, testclient_db_session):
    db = testclient_db_session
    db.add(AppSetting(key="sso_issuer", value="https://kc.example/realms/r"))
    db.add(AppSetting(key="sso_client_secret", value="s"))
    db.commit()

    url = "/api/v1/settings/sso"
    assert client.put(url, json={"issuer": "https://other.example/realms/r"}).status_code == 422
    assert client.put(url, json={"issuer": "https://kc.example/realms/r"}).status_code == 200
    assert client.put(
        url, json={"issuer": "https://other.example/realms/r", "client_secret": "n"},
    ).status_code == 200


def test_manager_cannot_touch_other_team(client, testclient_db_session):
    db = testclient_db_session
    own = BacklogItem(title="Своя", team="A")
    other = BacklogItem(title="Чужая", team="B")
    plan = PlanningScenario(name="S", team="B", year=2026, quarter="Q4", status="draft")
    db.add_all([own, other, plan])
    db.commit()

    previous = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id="u", role="manager", default_team="A",
    )
    try:
        calls = [
            client.post("/api/v1/backlog", json={"title": "x", "team": "B"}),
            client.patch(f"/api/v1/backlog/{own.id}", json={"team": "B"}),
            client.post(f"/api/v1/backlog/{other.id}/link-jira", json={"jira_key": "PRJ-1"}),
            client.put(f"/api/v1/planning/scenarios/{plan.id}/rules", json={"rules": []}),
            client.post(
                f"/api/v1/planning/scenarios/{plan.id}/copy-rules-from-scenario",
                params={"source_scenario_id": "x"},
            ),
            client.post("/api/v1/capacity/absences/import", json={
                "team": "B", "reason_id": "r",
                "rows": [{"employee_id": "e", "start_date": "2026-01-01", "end_date": "2026-01-02"}],
            }),
        ]
        assert [c.status_code for c in calls] == [403] * 6, [c.text for c in calls]
        assert client.post("/api/v1/backlog", json={"title": "x", "team": "A"}).status_code == 201
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        if previous:
            app.dependency_overrides[get_current_user] = previous
