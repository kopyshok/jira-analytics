"""Вход через корпоративный Keycloak по OpenID Connect.

Схема — код авторизации с PKCE. Проверочные значения (state, nonce, verifier)
живут в подписанной куке на 10 минут: сервер ничего не хранит между шагами,
поэтому вход работает и при нескольких копиях сервиса.

Сотрудник находится по почте. Новый получает учётку без доступа: роль
назначает администратор в сервисе.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlencode

import httpx
from jose import JWTError, jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.security import hash_password
from app.models.user import User, UserRole
from app.repositories.user_repository import UserRepository
from app.services.release_note_service import ReleaseNoteService

logger = logging.getLogger(__name__)

STATE_COOKIE = "sso_state"
STATE_COOKIE_PATH = "/api/v1/auth/sso"
STATE_TTL_SECONDS = 600
_TIMEOUT = 10
_repo = UserRepository()


class SsoError(Exception):
    """Вход не удался; code уходит в адрес страницы входа (?sso_error=code)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _issuer(s: Settings) -> str:
    return (s.oidc_issuer or "").rstrip("/")


def _discovery(s: Settings) -> dict:
    # ponytail: без кэша — вход редкий, два лишних запроса к Keycloak не заметны.
    r = httpx.get(f"{_issuer(s)}/.well-known/openid-configuration", timeout=_TIMEOUT)
    r.raise_for_status()
    return r.json()


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def start_login(s: Settings) -> tuple[str, str]:
    """Адрес страницы входа Keycloak и подписанная кука с проверочными значениями."""
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    conf = _discovery(s)
    query = urlencode({
        "response_type": "code",
        "client_id": s.oidc_client_id,
        "redirect_uri": s.oidc_redirect_uri,
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": _challenge(verifier),
        "code_challenge_method": "S256",
    })
    cookie = jwt.encode(
        {
            "state": state,
            "nonce": nonce,
            "verifier": verifier,
            "exp": datetime.utcnow() + timedelta(seconds=STATE_TTL_SECONDS),
        },
        s.jwt_secret_key,
        algorithm="HS256",
    )
    return f"{conf['authorization_endpoint']}?{query}", cookie


def finish_login(s: Settings, code: str, state: str, cookie: str) -> dict:
    """Обменять код на данные входа и проверить их. Возвращает утверждения
    из подписанного Keycloak токена (почта, имя)."""
    try:
        saved = jwt.decode(cookie, s.jwt_secret_key, algorithms=["HS256"])
    except JWTError as e:
        raise SsoError("expired") from e
    if not secrets.compare_digest(str(saved.get("state", "")), state):
        raise SsoError("expired")

    conf = _discovery(s)
    r = httpx.post(
        conf["token_endpoint"],
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": s.oidc_redirect_uri,
            "client_id": s.oidc_client_id,
            "client_secret": s.oidc_client_secret,
            "code_verifier": saved["verifier"],
        },
        timeout=_TIMEOUT,
    )
    if r.status_code != 200:
        logger.warning("Keycloak отказал в обмене кода: %s %s", r.status_code, r.text[:300])
        raise SsoError("failed")
    tokens = r.json()
    jwks = httpx.get(conf["jwks_uri"], timeout=_TIMEOUT).json()
    claims = jwt.decode(
        tokens["id_token"],
        jwks,
        algorithms=["RS256"],
        audience=s.oidc_client_id,
        issuer=_issuer(s),
        access_token=tokens.get("access_token"),
    )
    if not secrets.compare_digest(str(claims.get("nonce", "")), saved["nonce"]):
        raise SsoError("expired")
    # Неподтверждённой почте не верим: иначе сотрудник, сменивший у себя почту
    # на чужую, вошёл бы под чужой учёткой.
    if not claims.get("email") or claims.get("email_verified") is not True:
        raise SsoError("email")
    return claims


def find_or_create_user(db: Session, claims: dict) -> User:
    """Учётка по почте. Новая — без доступа, пароль случайный и никому не известен."""
    email = str(claims["email"]).strip().lower()
    user = _repo.get_by_email(db, email)
    if user is None:
        user = User(
            email=email,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            display_name=claims.get("name") or claims.get("preferred_username") or email,
            role=UserRole.no_access,
            is_active=True,
        )
        # Как при создании админом: без окна «Что нового» со всей историей.
        versions = ReleaseNoteService(db).list_published_versions()
        if versions:
            user.last_seen_release_version = versions[-1]
        try:
            user = _repo.create(db, user)
            logger.info("Вход через Keycloak: создана учётка без доступа %s", email)
        except IntegrityError:
            # Тот же сотрудник вошёл параллельно во второй вкладке.
            db.rollback()
            user = _repo.get_by_email(db, email)
            if user is None:
                raise
    if not user.is_active:
        raise SsoError("inactive")
    return user
