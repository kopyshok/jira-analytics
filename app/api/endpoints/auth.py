import logging

import httpx
from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from fastapi.responses import RedirectResponse
from jose import JWTError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.auth_deps import get_authenticated_user, get_current_user
from app.core.security import create_access_token, verify_password
from app.database import get_db
from app.models.user import User, UserRole
from app.services import sso
from app.repositories.user_repository import UserRepository
from app.schemas.user import LoginRequest, TokenResponse, UserResponse, UserTeamsUpdate

router = APIRouter()
_repo = UserRepository()
logger = logging.getLogger(__name__)


def _set_auth_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(
        key=s.auth_cookie_name,
        value=token,
        httponly=True,
        secure=bool(s.auth_cookie_secure),
        samesite=s.auth_cookie_samesite,  # type: ignore[arg-type]
        max_age=s.jwt_expire_hours * 3600,
        path="/",
    )


def _clear_auth_cookie(response: Response) -> None:
    s = get_settings()
    response.delete_cookie(key=s.auth_cookie_name, path="/")


@router.post("/login", response_model=TokenResponse)
def login(data: LoginRequest, response: Response, db: Session = Depends(get_db)) -> TokenResponse:
    policy = sso.password_policy(db)
    if policy == sso.PASSWORD_NONE:
        raise HTTPException(
            status_code=403,
            detail="Вход по паролю отключён. Войдите через корпоративный аккаунт",
        )
    user = _repo.get_by_email(db, data.email)
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Пользователь деактивирован")
    if policy == sso.PASSWORD_ADMINS and user.role != UserRole.admin:
        raise HTTPException(
            status_code=403,
            detail="По паролю входит только администратор. Войдите через корпоративный аккаунт",
        )
    token = _issue_token(user, via="password")
    _set_auth_cookie(response, token)
    return TokenResponse(access_token=token)


def _issue_token(user: User, via: str) -> str:
    """via — как вошли (password | sso): отключить пароли можно только из сессии sso."""
    return create_access_token(
        {"sub": user.id, "role": user.role.value, "default_team": user.default_team, "via": via},
        expires_hours=get_settings().jwt_expire_hours,
    )


def _frontend(path: str) -> str:
    return get_settings().oidc_frontend_url.rstrip("/") + path


def _login_error(code: str) -> RedirectResponse:
    resp = RedirectResponse(_frontend(f"/login?sso_error={code}"), status_code=302)
    # Неудачный вход не должен оставить прежнюю сессию в этом браузере.
    _clear_auth_cookie(resp)
    return resp


_SSO_OFF = "Вход через корпоративный аккаунт не настроен"


@router.get("/sso/config")
def sso_config(db: Session = Depends(get_db)) -> dict:
    """Показывать ли кнопку корпоративного входа и форму с паролем."""
    policy = sso.password_policy(db)
    return {"enabled": policy != sso.PASSWORD_ALL, "password_login": policy != sso.PASSWORD_NONE}


@router.get("/sso/login")
def sso_login(db: Session = Depends(get_db)) -> RedirectResponse:
    s = get_settings()
    cfg = sso.load_config(db)
    if cfg is None:
        raise HTTPException(status_code=404, detail=_SSO_OFF)
    try:
        url, cookie = sso.start_login(cfg, s.jwt_secret_key or "")
    except (httpx.HTTPError, KeyError, ValueError):
        logger.exception("Keycloak недоступен")
        return _login_error("unavailable")
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(
        key=sso.STATE_COOKIE,
        value=cookie,
        httponly=True,
        secure=bool(s.auth_cookie_secure),
        samesite="lax",  # кука должна прийти при возврате из Keycloak
        max_age=sso.STATE_TTL_SECONDS,
        path=sso.STATE_COOKIE_PATH,
    )
    return resp


@router.get("/sso/callback")
def sso_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    sso_state: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    s = get_settings()
    cfg = sso.load_config(db)
    if cfg is None:
        raise HTTPException(status_code=404, detail=_SSO_OFF)
    try:
        if error:
            raise sso.SsoError("denied")
        if not code or not state or not sso_state:
            raise sso.SsoError("expired")
        claims = sso.finish_login(cfg, s.jwt_secret_key or "", code, state, sso_state)
        user = sso.find_or_create_user(db, claims)
        token = _issue_token(user, via="sso")
    except sso.SsoError as e:
        resp = _login_error(e.code)
    except (httpx.HTTPError, JWTError, KeyError, ValueError):
        logger.exception("Вход через Keycloak не удался")
        resp = _login_error("failed")
    else:
        resp = RedirectResponse(_frontend("/"), status_code=302)
        _set_auth_cookie(resp, token)
    resp.delete_cookie(key=sso.STATE_COOKIE, path=sso.STATE_COOKIE_PATH)
    return resp


@router.get("/admins")
def list_admins(
    _: User = Depends(get_authenticated_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    """К кому обратиться за доступом: видно и пользователю без доступа."""
    admins = (
        db.query(User)
        .filter(User.role == UserRole.admin, User.is_active.is_(True))
        .order_by(User.display_name)
        .all()
    )
    return [{"display_name": a.display_name, "email": a.email} for a in admins]


@router.post("/logout", status_code=204)
def logout(response: Response) -> Response:
    _clear_auth_cookie(response)
    response.status_code = 204
    return response


@router.get("/me", response_model=UserResponse)
def me(user: User = Depends(get_authenticated_user)) -> UserResponse:
    return UserResponse.model_validate(user)


@router.put("/me/teams", response_model=UserResponse)
def update_my_teams(
    data: UserTeamsUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserResponse:
    user.selected_teams = data.teams
    user.selected_subgroups = data.subgroups
    return UserResponse.model_validate(_repo.update(db, user))
