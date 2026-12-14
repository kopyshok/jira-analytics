"""Вход через Keycloak: учётка без доступа, поиск по почте, проверки токена."""

import time
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jose import jwk, jwt

from app.config import get_settings
from app.core.security import hash_password
from app.database import get_db
from app.main import app
from app.models.app_setting import AppSetting
from app.models.user import User, UserRole
from app.services import sso

pytestmark = pytest.mark.no_auth_bypass

ISSUER = "https://kc.test/realms/company"
CLIENT_ID = "jira-analytics"

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PRIVATE_PEM = _key.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()
_PUBLIC_PEM = _key.public_key().public_bytes(
    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
).decode()
_JWKS = {"keys": [{**jwk.construct(_PUBLIC_PEM, "RS256").to_dict(), "kid": "k1", "use": "sig"}]}


class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, ""

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


@pytest.fixture
def kc(monkeypatch, testclient_db_session):
    """Включённый вход и подставной Keycloak; claims — что вернёт токен."""
    for key, value in {
        sso.KEY_ENABLED: "true",
        sso.KEY_ISSUER: ISSUER,
        sso.KEY_CLIENT_ID: CLIENT_ID,
        sso.KEY_CLIENT_SECRET: "secret",
        sso.KEY_REDIRECT_URI: "http://testserver/api/v1/auth/sso/callback",
    }.items():
        testclient_db_session.add(AppSetting(key=key, value=value))
    testclient_db_session.commit()
    s = get_settings()
    monkeypatch.setattr(s, "oidc_frontend_url", "")
    monkeypatch.setattr(s, "auth_cookie_secure", False)
    conf = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/protocol/openid-connect/auth",
        "token_endpoint": f"{ISSUER}/protocol/openid-connect/token",
        "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
    }
    state = {"claims": {}}

    def fake_get(url, **_):
        if url.endswith("/.well-known/openid-configuration"):
            return _Resp(conf)
        return _Resp(_JWKS)

    def fake_post(url, data, **_):
        assert data["client_secret"] == "secret" and data["code_verifier"]
        claims = {
            "iss": ISSUER, "aud": CLIENT_ID, "sub": "kc-1",
            "exp": int(time.time()) + 300, "iat": int(time.time()),
            "nonce": state["nonce"], "email_verified": True,
            **state["claims"],
        }
        token = jwt.encode(claims, _PRIVATE_PEM, algorithm="RS256", headers={"kid": "k1"})
        return _Resp({"id_token": token})

    monkeypatch.setattr(sso.httpx, "get", fake_get)
    monkeypatch.setattr(sso.httpx, "post", fake_post)
    return state


@pytest.fixture
def client(testclient_db_session):
    app.dependency_overrides[get_db] = lambda: testclient_db_session
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


def _seed(db, email, role=UserRole.manager):
    u = User(id=str(uuid.uuid4()), email=email, password_hash=hash_password("password123"),
             display_name=email, role=role, is_active=True)
    db.add(u)
    db.commit()
    return u


def _sso_login(client, kc, claims, *, state_override=None):
    r = client.get("/api/v1/auth/sso/login")
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == [CLIENT_ID]
    cookie = r.cookies[sso.STATE_COOKIE]
    kc["nonce"] = jwt.decode(cookie, get_settings().jwt_secret_key, algorithms=["HS256"])["nonce"]
    kc["claims"] = claims
    client.cookies.set(sso.STATE_COOKIE, cookie)
    return client.get(
        "/api/v1/auth/sso/callback",
        params={"code": "c1", "state": state_override or q["state"][0]},
    )


def test_new_employee_gets_account_without_access(client, kc, testclient_db_session):
    _seed(testclient_db_session, "boss@example.com", UserRole.admin)
    r = _sso_login(client, kc, {"email": "New.Person@Example.com", "name": "Новый Сотрудник"})
    assert r.status_code == 302 and r.headers["location"] == "/"
    token = r.cookies["access_token"]

    user = testclient_db_session.query(User).filter_by(email="new.person@example.com").one()
    assert user.role == UserRole.no_access and user.display_name == "Новый Сотрудник"

    h = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/auth/me", headers=h).json()["role"] == "no_access"
    admins = client.get("/api/v1/auth/admins", headers=h).json()
    assert {"display_name": "boss@example.com", "email": "boss@example.com"} in admins
    assert all(a["email"] != "new.person@example.com" for a in admins)
    # Разделы закрыты на сервере.
    assert client.get("/api/v1/teams", headers=h).status_code == 403
    assert client.get("/api/v1/admin/users/", headers=h).status_code == 403


def test_existing_account_found_by_email_role_kept(client, kc, testclient_db_session):
    _seed(testclient_db_session, "lead@example.com", UserRole.manager)
    r = _sso_login(client, kc, {"email": "LEAD@example.com"})
    assert r.status_code == 302 and r.headers["location"] == "/"
    users = testclient_db_session.query(User).filter(User.email.like("lead@%")).all()
    assert len(users) == 1 and users[0].role == UserRole.manager


def test_forged_state_rejected(client, kc, testclient_db_session):
    r = _sso_login(client, kc, {"email": "x@example.com"}, state_override="forged")
    assert r.headers["location"] == "/login?sso_error=expired"
    assert "access_token" not in r.cookies
    assert testclient_db_session.query(User).filter_by(email="x@example.com").count() == 0


def test_unverified_email_rejected(client, kc, testclient_db_session):
    _seed(testclient_db_session, "boss@example.com", UserRole.admin)
    r = _sso_login(client, kc, {"email": "boss@example.com", "email_verified": False})
    assert r.headers["location"] == "/login?sso_error=email"
    assert "access_token" not in r.cookies


def test_wrong_audience_rejected(client, kc, testclient_db_session):
    r = _sso_login(client, kc, {"email": "x@example.com", "aud": "other-app"})
    assert r.headers["location"] == "/login?sso_error=failed"
    assert testclient_db_session.query(User).filter_by(email="x@example.com").count() == 0


def test_inactive_account_rejected(client, kc, testclient_db_session):
    u = _seed(testclient_db_session, "gone@example.com")
    u.is_active = False
    testclient_db_session.commit()
    r = _sso_login(client, kc, {"email": "gone@example.com"})
    assert r.headers["location"] == "/login?sso_error=inactive"


def test_password_login_only_for_admin_when_sso_on(client, kc, testclient_db_session):
    _seed(testclient_db_session, "m@example.com", UserRole.manager)
    _seed(testclient_db_session, "a@example.com", UserRole.admin)
    body = {"password": "password123"}
    assert client.post("/api/v1/auth/login", json={**body, "email": "m@example.com"}).status_code == 403
    assert client.post("/api/v1/auth/login", json={**body, "email": "a@example.com"}).status_code == 200


def test_other_account_forces_keycloak_login_form(client, kc):
    r = client.get("/api/v1/auth/sso/login", params={"other": "true"})
    assert parse_qs(urlparse(r.headers["location"]).query)["prompt"] == ["login"]
    r = client.get("/api/v1/auth/sso/login")
    assert "prompt" not in parse_qs(urlparse(r.headers["location"]).query)


def test_sso_off_by_default(client):
    assert client.get("/api/v1/auth/sso/config").json() == {"enabled": False}
    assert client.get("/api/v1/auth/sso/login").status_code == 404
