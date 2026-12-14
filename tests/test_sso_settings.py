"""Настройки корпоративного входа в «Настройках»: секрет не отдаётся,
включить можно только заполненные, выключение возвращает пароль всем."""

import uuid

from fastapi.testclient import TestClient

from app.core.security import hash_password
from app.database import get_db
from app.main import app
from app.models.user import User, UserRole
from app.services import sso

FULL = {
    "issuer": "kc.test/realms/company/",
    "client_id": "jira-analytics",
    "client_secret": "s3cret",
    "redirect_uri": "http://testserver/api/v1/auth/sso/callback",
}


def _client(db):
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_enable_requires_all_fields(testclient_db_session):
    c = _client(testclient_db_session)
    try:
        r = c.put("/api/v1/settings/sso", json={"enabled": True, "issuer": "https://kc.test/realms/x"})
        assert r.status_code == 422
        assert c.get("/api/v1/settings/sso").json()["enabled"] is False
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_save_hides_secret_and_turns_login_on_and_off(testclient_db_session):
    db = testclient_db_session
    db.add(User(id=str(uuid.uuid4()), email="m@example.com", password_hash=hash_password("password123"),
                display_name="m", role=UserRole.manager, is_active=True))
    db.commit()
    c = _client(db)
    login = {"email": "m@example.com", "password": "password123"}
    try:
        r = c.put("/api/v1/settings/sso", json={**FULL, "enabled": True})
        assert r.status_code == 200
        body = r.json()
        assert body == {
            "enabled": True,
            "password_login_off": False,
            "issuer": "https://kc.test/realms/company",
            "client_id": "jira-analytics",
            "has_secret": True,
            "redirect_uri": FULL["redirect_uri"],
        }
        assert "s3cret" not in r.text
        assert c.get("/api/v1/auth/sso/config").json() == {"enabled": True, "password_login": True}
        assert c.post("/api/v1/auth/login", json=login).status_code == 403

        # Пустой секрет при сохранении не стирает сохранённый.
        c.put("/api/v1/settings/sso", json={"client_secret": "", "enabled": False})
        assert sso.read_settings(db)[sso.KEY_CLIENT_SECRET] == "s3cret"
        assert c.get("/api/v1/auth/sso/config").json() == {"enabled": False, "password_login": True}
        assert c.post("/api/v1/auth/login", json=login).status_code == 200
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_secret_not_readable_through_generic_settings(testclient_db_session):
    c = _client(testclient_db_session)
    try:
        c.put("/api/v1/settings/sso", json=FULL)
        assert c.get(f"/api/v1/settings/generic/{sso.KEY_CLIENT_SECRET}").status_code in (400, 403, 404)
    finally:
        app.dependency_overrides.pop(get_db, None)


def _token(via: str) -> dict:
    from app.core.security import create_access_token
    from tests.conftest import STUB_USER_ID
    return {"Authorization": f"Bearer {create_access_token({'sub': STUB_USER_ID, 'via': via}, 1)}"}


def test_password_off_for_everyone_only_from_sso_session(testclient_db_session):
    db = testclient_db_session
    db.add(User(id=str(uuid.uuid4()), email="a@example.com", password_hash=hash_password("password123"),
                display_name="a", role=UserRole.admin, is_active=True))
    db.commit()
    c = _client(db)
    admin = {"email": "a@example.com", "password": "password123"}
    try:
        assert c.put("/api/v1/settings/sso", json={**FULL, "enabled": True}).status_code == 200

        # Из сессии, открытой паролем, — нельзя: вдруг корпоративный вход не работает.
        r = c.put("/api/v1/settings/sso", json={"password_login_off": True}, headers=_token("password"))
        assert r.status_code == 422
        assert c.post("/api/v1/auth/login", json=admin).status_code == 200

        r = c.put("/api/v1/settings/sso", json={"password_login_off": True}, headers=_token("sso"))
        assert r.status_code == 200 and r.json()["password_login_off"] is True
        assert c.get("/api/v1/auth/sso/config").json() == {"enabled": True, "password_login": False}
        assert c.post("/api/v1/auth/login", json=admin).status_code == 403

        # Выключили корпоративный вход — пароль возвращается всем, запрет снят.
        r = c.put("/api/v1/settings/sso", json={"enabled": False})
        assert r.json()["password_login_off"] is False
        assert c.post("/api/v1/auth/login", json=admin).status_code == 200
    finally:
        app.dependency_overrides.pop(get_db, None)
