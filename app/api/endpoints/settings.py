"""Settings API endpoints — manage Jira credentials via UI."""

import re
import httpx
import json
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Issue
from app.models.app_setting import AppSetting
from app.models.sync_state import SyncState
from app.connectors.jira_client import JiraClient, JiraClientError, JiraAuthError
from app.connectors.confluence_client import ConfluenceClient, ConfluenceClientError
from app.services.finance_fields import BY_SETTING as FINANCE_BY_SETTING
from app.services.plan_sources import PLAN_HOURS_SETTING_KEYS, field_layout, parse_field_setting
from app.services.jira_migration.fields import FIELD_SETTING_RE
from app.services.jira_migration.state import STATE_DONE, get_migration_state
from app.services.token_renewal import expiry_known, load_state, renewal_status, state_key
from app.services import mgmt_hours, sso
from app.core.auth_deps import get_login_method
from app.core.ai_deps import require_ai_enabled
from app.services.llm.base import ConfigurationError
from app.services.llm.litellm import LiteLLMProvider, load_litellm_settings

from app.services.stage_rules import Rules, read_rules, team_row, apply_rules
from app.services.event_bus import get_event_bus

router = APIRouter()

FIELDS_LOCKED_MESSAGE = "Поля Jira настраиваются на странице переезда, пока переезд не завершён"


def _with_scheme(base_url: str) -> str:
    """Достроить схему адресу Jira, если её не указали.

    Без схемы ссылки на задачи в разделе KPI (и везде, где base_url
    используется для формирования ``.../browse/KEY``) получались
    относительными и вели в никуда.
    """
    trimmed = base_url.strip()
    if trimmed and not re.match(r"^https?://", trimmed, re.IGNORECASE):
        return f"https://{trimmed}"
    return trimmed


# --- Schemas ---

class JiraSettingsResponse(BaseModel):
    base_url: Optional[str] = None
    has_token: bool = False
    token_expires_at: Optional[str] = None
    token_expiry_known: bool = False


class JiraSettingsUpdate(BaseModel):
    api_token: Optional[str] = None
    base_url: Optional[str] = None
    token_expires_at: Optional[AwareDatetime] = None


class SettingUpdate(BaseModel):
    key: str
    value: Optional[str] = None


class JiraTestRequest(BaseModel):
    api_token: str
    base_url: str


class JiraTestResponse(BaseModel):
    connected: bool
    user_name: Optional[str] = None
    user_email: Optional[str] = None
    error: Optional[str] = None


class ConfluenceSettingsResponse(BaseModel):
    base_url: Optional[str] = None
    has_token: bool = False
    token_expires_at: Optional[str] = None
    token_expiry_known: bool = False


class ConfluenceSettingsUpdate(BaseModel):
    base_url: Optional[str] = None
    api_token: Optional[str] = None
    token_expires_at: Optional[AwareDatetime] = None


class ConfluenceTestResponse(BaseModel):
    connected: bool
    user_name: Optional[str] = None
    error: Optional[str] = None


# --- Helpers ---

def _get_setting(db: Session, key: str) -> Optional[str]:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    return row.value if row else None


def _set_setting(db: Session, key: str, value: Optional[str]) -> None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))


LLM_KEYS = (
    "llm_provider",
    "llm_gemini_api_key",
    "llm_gemini_model",
    "llm_openrouter_api_key",
    "llm_openrouter_model",
    "llm_openrouter_fallback_models",
    "llm_deepseek_api_key",
    "llm_deepseek_model",
    "llm_omniroute_base_url",
    "llm_omniroute_api_key",
    "llm_omniroute_model",
    "llm_project_summary_system_prompt",
)


def _is_allowed_generic_key(key: str) -> bool:
    """Limit generic settings to non-secret UI/runtime keys."""
    if key in LLM_KEYS:
        return True
    if key in ("ai_enabled", "planning_multi_team_by_epics", "planning_opo_cutoff", "planning_quarter_results"):
        return True
    # Даты вкладки «Синхронизация → Дополнительно» отдаёт GET /sync/reload-dates:
    # вкладка открыта всем, а этот роутер — только администратору.
    return key.startswith("ui_") or (key.startswith("jira_") and key.endswith("_field_id"))


# --- Endpoints ---

def _save_token_expiry(db: Session, system: str, expires: Optional[datetime]) -> None:
    """Сохранить указанный срок текущего ключа, не меняя принадлежность служебных ключей."""
    db.flush()
    if not _get_setting(db, f"{system}_api_token"):
        raise HTTPException(status_code=400, detail="Сначала сохраните ключ")
    state = load_state(db, system)
    state["expires_at"] = expires.astimezone(timezone.utc).isoformat() if expires else None
    _set_setting(db, state_key(system), json.dumps(state))


def _jira_settings(db: Session) -> JiraSettingsResponse:
    state = load_state(db, "jira")
    return JiraSettingsResponse(
        base_url=_get_setting(db, "jira_base_url"),
        has_token=_get_setting(db, "jira_api_token") is not None,
        token_expires_at=state.get("expires_at") if expiry_known(state) else None,
        token_expiry_known=expiry_known(state),
    )


@router.get("/jira", response_model=JiraSettingsResponse)
def get_jira_settings(db: Session = Depends(get_db)):
    """Получить сохранённые Jira-настройки (токен не возвращается)."""
    return _jira_settings(db)


@router.put("/jira", response_model=JiraSettingsResponse)
def save_jira_settings(
    body: JiraSettingsUpdate,
    db: Session = Depends(get_db),
):
    """Сохранить адрес Jira и персональный токен в БД."""
    if body.api_token is not None:
        _set_setting(db, "jira_api_token", body.api_token.strip())
        # Срок старого ключа не относится к новому.
        _set_setting(db, state_key("jira"), None)
    if "token_expires_at" in body.model_fields_set:
        _save_token_expiry(db, "jira", body.token_expires_at)
    if body.base_url is not None:
        _set_setting(db, "jira_base_url", _with_scheme(body.base_url))
    db.commit()
    return _jira_settings(db)


def _check_plan_hours_fields(db: Session, key: str, value: Optional[str]) -> None:
    """Поля оценки роли: мусорный список не сохраняем, смена полей, их вида
    или порядка — перечитать все задачи при следующем синке (одни названия
    не в счёт).

    Синк задач берёт из Jira только изменённые с прошлого раза. Без сброса
    курсора у старых задач не появились бы значения новых полей и споры.
    """
    new_specs = parse_field_setting(value)
    if value and value.strip().startswith("[") and not new_specs:
        raise HTTPException(
            status_code=422, detail="В списке полей оценки нет ни одного поля Jira",
        )
    if field_layout(_get_setting(db, key)) != field_layout(value):
        for state in db.query(SyncState).filter(SyncState.entity_name == "issues"):
            state.last_success_at = None


def _reset_finance_field(db: Session, key: str, value: Optional[str]) -> None:
    """Финансовое поле сменили или выключили: суммы прежнего поля стираем.

    Новые значения придут следующей синхронизацией — она перечитает все задачи,
    иначе у давно не менявшихся проектов колонка осталась бы пустой.
    """
    if (_get_setting(db, key) or "").strip() == (value or "").strip():
        return
    column = getattr(Issue, FINANCE_BY_SETTING[key].key)
    db.query(Issue).filter(column.isnot(None)).update({column: None}, synchronize_session=False)
    if (value or "").strip():
        for state in db.query(SyncState).filter(SyncState.entity_name == "issues"):
            state.last_success_at = None


class LiteLLMConnection(BaseModel):
    base_url: str
    api_key: str = ""
    model: str = ""


@router.get("/litellm")
def get_litellm_settings(db: Session = Depends(get_db)) -> dict:
    settings = load_litellm_settings(db)
    return {
        "base_url": settings.get("llm_litellm_base_url", ""),
        "model": settings.get("llm_litellm_model", ""),
        "has_key": bool(settings.get("llm_litellm_api_key")),
    }


def _litellm_connection(body: LiteLLMConnection, db: Session) -> LiteLLMProvider:
    # Не отправляем сохранённый ключ на другой адрес.
    key = body.api_key.strip()
    if not key:
        saved = load_litellm_settings(db)
        if body.base_url.strip().rstrip("/") == saved.get("llm_litellm_base_url"):
            key = saved.get("llm_litellm_api_key", "")
    try:
        return LiteLLMProvider(body.base_url, key, body.model)
    except ConfigurationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/litellm/models", dependencies=[Depends(require_ai_enabled)])
async def list_litellm_models(body: LiteLLMConnection, db: Session = Depends(get_db)) -> list[str]:
    """Проверить адрес и ключ до смены рабочего провайдера."""
    provider = await run_in_threadpool(_litellm_connection, body, db)
    try:
        return await provider.list_models()
    except ConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.put("/litellm", dependencies=[Depends(require_ai_enabled)])
def save_litellm_settings(body: LiteLLMConnection, db: Session = Depends(get_db)) -> dict:
    provider = _litellm_connection(body, db)
    if not provider.model:
        raise HTTPException(status_code=400, detail="Выберите модель LiteLLM.")
    _set_setting(db, "llm_litellm_base_url", provider.base_url)
    _set_setting(db, "llm_litellm_api_key", provider.api_key)
    _set_setting(db, "llm_litellm_model", provider.model)
    _set_setting(db, "llm_provider", provider.name)
    db.commit()
    return get_litellm_settings(db)


@router.put("/generic")
def save_generic_setting(body: SettingUpdate, db: Session = Depends(get_db)):
    """Сохранить произвольную настройку (key → value)."""
    if not _is_allowed_generic_key(body.key):
        raise HTTPException(status_code=403, detail="Setting key is not allowed")
    if FIELD_SETTING_RE.match(body.key) and get_migration_state(db) != STATE_DONE:
        # Применение переезда перепишет поля из снимка облачных настроек: правка здесь потерялась бы.
        raise HTTPException(status_code=409, detail=FIELDS_LOCKED_MESSAGE)
    if body.key in PLAN_HOURS_SETTING_KEYS:
        _check_plan_hours_fields(db, body.key, body.value)
    if body.key in FINANCE_BY_SETTING:
        _reset_finance_field(db, body.key, body.value)
    _set_setting(db, body.key, body.value)
    db.commit()
    return {"key": body.key, "ok": True}


@router.get("/generic/{key}")
def get_generic_setting(key: str, db: Session = Depends(get_db)):
    """Прочитать произвольную настройку по ключу."""
    if not _is_allowed_generic_key(key):
        raise HTTPException(status_code=403, detail="Setting key is not allowed")
    return {"key": key, "value": _get_setting(db, key)}


@router.post("/jira/test", response_model=JiraTestResponse)
async def test_jira_credentials(body: JiraTestRequest):
    """Проверить подключение к Jira с указанными credentials (без сохранения)."""
    # Пустой токен клиент подменил бы токеном из .env и отправил его
    # на присланный адрес.
    if not body.api_token.strip():
        raise HTTPException(status_code=400, detail="Укажите персональный токен Jira")
    try:
        async with JiraClient(
            base_url=_with_scheme(body.base_url),
            api_token=body.api_token,
        ) as jira:
            user = await jira.get_myself()
            return JiraTestResponse(
                connected=True,
                user_name=user.display_name,
                user_email=user.email,
            )
    except JiraAuthError as e:
        return JiraTestResponse(connected=False, error=f"Ошибка аутентификации: {e}")
    except JiraClientError as e:
        return JiraTestResponse(connected=False, error=str(e))


@router.get("/token-renewal")
def get_token_renewal(db: Session = Depends(get_db)):
    """Самопродление токенов Jira и Confluence: включено ли, до какого числа ключ, последняя ошибка."""
    return renewal_status(db)


def _confluence_settings(db: Session) -> ConfluenceSettingsResponse:
    state = load_state(db, "confluence")
    return ConfluenceSettingsResponse(
        base_url=_get_setting(db, "confluence_base_url"),
        has_token=_get_setting(db, "confluence_api_token") is not None,
        token_expires_at=state.get("expires_at") if expiry_known(state) else None,
        token_expiry_known=expiry_known(state),
    )


@router.get("/confluence", response_model=ConfluenceSettingsResponse)
def get_confluence_settings(db: Session = Depends(get_db)):
    """Адрес Confluence и признак сохранённого токена (сам токен не отдаём)."""
    return _confluence_settings(db)


@router.put("/confluence", response_model=ConfluenceSettingsResponse)
def save_confluence_settings(
    body: ConfluenceSettingsUpdate,
    db: Session = Depends(get_db),
):
    """Сохранить адрес Confluence и персональный токен."""
    if body.base_url is not None:
        _set_setting(db, "confluence_base_url", _with_scheme(body.base_url))
    if body.api_token is not None:
        _set_setting(db, "confluence_api_token", body.api_token.strip())
        _set_setting(db, state_key("confluence"), None)
    if "token_expires_at" in body.model_fields_set:
        _save_token_expiry(db, "confluence", body.token_expires_at)
    db.commit()
    return _confluence_settings(db)


@router.post("/confluence/test", response_model=ConfluenceTestResponse)
async def test_confluence_connection(db: Session = Depends(get_db)):
    """Проверить подключение к Confluence с сохранёнными адресом и токеном."""
    try:
        confluence = await run_in_threadpool(ConfluenceClient.from_db, db)
        async with confluence as client:
            user = await client.get_current_user()
    except ConfluenceClientError as e:
        return ConfluenceTestResponse(connected=False, error=str(e))
    except httpx.HTTPError as e:
        return ConfluenceTestResponse(connected=False, error=f"Нет связи с Confluence: {e}")
    return ConfluenceTestResponse(
        connected=True,
        user_name=user.get("displayName") or user.get("username"),
    )


# --- Корпоративный вход (Keycloak) ---

class SsoSettingsResponse(BaseModel):
    enabled: bool = False
    password_login_off: bool = False
    issuer: Optional[str] = None
    client_id: Optional[str] = None
    has_secret: bool = False
    redirect_uri: Optional[str] = None


class SsoSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    password_login_off: Optional[bool] = None
    issuer: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    redirect_uri: Optional[str] = None


class SsoTestResponse(BaseModel):
    connected: bool
    error: Optional[str] = None


def _sso_settings(db: Session) -> SsoSettingsResponse:
    v = sso.read_settings(db)
    return SsoSettingsResponse(
        enabled=v.get(sso.KEY_ENABLED) == "true",
        password_login_off=v.get(sso.KEY_PASSWORD_OFF) == "true",
        issuer=v.get(sso.KEY_ISSUER),
        client_id=v.get(sso.KEY_CLIENT_ID),
        has_secret=sso.KEY_CLIENT_SECRET in v,
        redirect_uri=v.get(sso.KEY_REDIRECT_URI),
    )


@router.get("/sso", response_model=SsoSettingsResponse)
def get_sso_settings(db: Session = Depends(get_db)):
    """Настройки корпоративного входа (секрет не отдаётся)."""
    return _sso_settings(db)


@router.put("/sso", response_model=SsoSettingsResponse)
def save_sso_settings(
    body: SsoSettingsUpdate,
    db: Session = Depends(get_db),
    login_method: Optional[str] = Depends(get_login_method),
):
    """Сохранить настройки входа. Включить можно только заполненные.

    Отключить пароль всем можно только из сессии, открытой корпоративным входом:
    так видно, что администратор сможет войти и без пароля."""
    current = sso.read_settings(db)
    was_password_off = current.get(sso.KEY_PASSWORD_OFF) == "true"
    changes = (
        (sso.KEY_ISSUER, body.issuer and _with_scheme(body.issuer).rstrip("/")),
        (sso.KEY_CLIENT_ID, body.client_id),
        (sso.KEY_REDIRECT_URI, body.redirect_uri),
    )
    # Пока пароль выключен для всех, испорченный адрес или секрет запер бы и администраторов.
    if was_password_off and body.enabled is not False and body.password_login_off is not False:
        edits_connection = bool(body.client_secret) or any(
            value is not None and (value.strip() or None) != current.get(key) for key, value in changes
        )
        if edits_connection:
            raise HTTPException(status_code=409, detail="Сначала верните вход по паролю")
    # Сохранённый секрет не отправляем на новый адрес.
    new_issuer = (changes[0][1] or "").strip()
    if (new_issuer and current.get(sso.KEY_ISSUER) not in (None, "", new_issuer)
            and current.get(sso.KEY_CLIENT_SECRET) and not body.client_secret):
        raise HTTPException(status_code=422, detail="При смене адреса введите секрет заново")
    for key, value in changes:
        if value is not None:
            _set_setting(db, key, value.strip() or None)
    if body.client_secret:  # пустое поле — секрет не менять
        _set_setting(db, sso.KEY_CLIENT_SECRET, body.client_secret.strip())
    if body.enabled is not None:
        _set_setting(db, sso.KEY_ENABLED, "true" if body.enabled else "false")
    if body.password_login_off is not None:
        _set_setting(db, sso.KEY_PASSWORD_OFF, "true" if body.password_login_off else "false")
    if body.enabled is False:
        # Без корпоративного входа пароль нужен всем — запрет снимаем.
        _set_setting(db, sso.KEY_PASSWORD_OFF, "false")
    db.flush()
    values = sso.read_settings(db)
    error = None
    if body.enabled and sso.config_from(values) is None:
        error = "Чтобы включить вход, заполните адрес, номер приложения, секрет и адрес возврата"
    elif values.get(sso.KEY_PASSWORD_OFF) == "true" and not was_password_off:
        if values.get(sso.KEY_ENABLED) != "true":
            error = "Сначала включите вход через корпоративный аккаунт"
        elif login_method != "sso":
            error = ("Отключить вход по паролю можно, только войдя через корпоративный аккаунт: "
                     "так сервис убедится, что вы сможете войти без пароля")
    if error:
        db.rollback()
        raise HTTPException(status_code=422, detail=error)
    db.commit()
    return _sso_settings(db)


@router.post("/sso/test", response_model=SsoTestResponse)
def test_sso_settings(db: Session = Depends(get_db)):
    """Проверить, что сервер видит Keycloak по сохранённому адресу."""
    cfg = sso.config_from(sso.read_settings(db))
    if cfg is None:
        return SsoTestResponse(connected=False, error="Сначала заполните и сохраните все поля")
    try:
        conf = sso.discovery(cfg)
    except (httpx.HTTPError, ValueError) as e:
        return SsoTestResponse(connected=False, error=f"Нет связи с Keycloak: {e}")
    if str(conf.get("issuer", "")).rstrip("/") != cfg.issuer:
        return SsoTestResponse(
            connected=False,
            error=f"Keycloak называет себя иначе: {conf.get('issuer')}. Проверьте адрес",
        )
    return SsoTestResponse(connected=True)


@router.get("/stage-rules")
def stage_rules(team: Optional[str] = None, db: Session = Depends(get_db)):
    """Правила одной команды или всего реестра для таблицы администратора."""
    if team is not None:
        return read_rules(team_row(db, team))
    from app.models.team import Team
    from app.services.team_registry_service import TeamRegistryService
    TeamRegistryService(db).sync_names()
    return [
        {"team": row.name, **read_rules(row).model_dump()}
        for row in db.query(Team).order_by(Team.name)
    ]

@router.put("/stage-rules")
def update_stage_rules(team: str, body: Rules, db: Session = Depends(get_db)):
    result=apply_rules(db,team,body)
    get_event_bus().publish_nowait({"type":"entity_changed","entities":["issues","backlog","projects","planning"]})
    return result


class MgmtHoursRule(BaseModel):
    """Правило «часы управления на эпиках»: оба условия действуют вместе."""

    start: Optional[date] = None
    phrase: str = Field("", max_length=200)


@router.get("/mgmt-hours", response_model=MgmtHoursRule)
def get_mgmt_hours_rule(db: Session = Depends(get_db)):
    rule = mgmt_hours.read_rule(db)
    return MgmtHoursRule(start=rule.start, phrase=rule.phrase)


@router.put("/mgmt-hours", response_model=MgmtHoursRule)
def save_mgmt_hours_rule(body: MgmtHoursRule, db: Session = Depends(get_db)):
    """Сохранить правило. Оба поля пустые — правило выключено."""
    saved = MgmtHoursRule(start=body.start, phrase=body.phrase.strip())
    _set_setting(db, mgmt_hours.KEY_FROM, saved.start.isoformat() if saved.start else "")
    _set_setting(db, mgmt_hours.KEY_PHRASE, saved.phrase)
    db.commit()
    # Факт проектов, отчёты и KPI считаются по правилу — обновляем экраны у всех.
    get_event_bus().publish_nowait({"type": "entity_changed", "entities": ["issues", "planning"]})
    return saved
