"""Аудит 16.12: запись календаря и причин отсутствий, вход через SSO."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.auth_deps import require_admin
from app.database import get_db
from app.main import app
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
