"""Sync service - orchestrates Jira data synchronization."""

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import (
    Any, AsyncIterator, Awaitable, Callable, Iterable, Iterator, List, Optional, Tuple,
)
import json
import logging
import math

from sqlalchemy import ColumnElement, event
from sqlalchemy.orm import Session

from app.connectors.jira_client import (
    JIRA_WALL_CLOCK_TZ,
    JiraAuthError,
    JiraClient,
    JiraClientError,
    JiraNetworkError,
    JiraRateLimitError,
    JiraTimeoutError,
)
from app.connectors.changelog import (
    category_changed_at,
    is_complete,
    status_changes,
    status_only,
)
from app.connectors.jql import jql_quote
from app.connectors.schemas import (
    JiraProjectSchema,
    JiraIssueSchema,
    JiraWorklogSchema,
    JiraCommentSchema,
    JiraUserSchema,
)
from app.models import (
    Employee, EmployeeAccountAlias, Project, Issue, IssueLink, Worklog, Comment,
    SyncState, ScopeProject,
)
from app.models.app_setting import AppSetting
from app.services.jira_migration.state import CLOUD_PREFIX, ensure_sync_allowed
from app.services.backlog_service import is_cancel_like, switch_off_if_became_service_epic
from app.services.plan_sources import (
    PLAN_HOURS_SETTING_KEYS,
    ROLE_SETTING_KEYS,
    build_candidates,
    candidates_to_json,
    field_layout,
    fingerprint,
    parse_field_setting,
    resolve_role,
)
from app.repositories.base import BaseRepository


def _extract_team_values(extra: dict, field_id: Optional[str]) -> List[str]:
    """Вытащить значения team-поля из raw ``fields`` (см. JiraIssueFieldsSchema._extra).

    Jira кастомные поля команды встречаются в трёх формах:
    - ``None`` — не установлено
    - ``{"value": "Team A"}`` — single-select
    - ``[{"value": "Team A"}, {"value": "Team B"}]`` — multi-select
    - ``"Team A"`` — plain text (редко)
    """
    if not field_id:
        return []
    value = extra.get(field_id)
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        v = value.get("value")
        return [v] if v else []
    if isinstance(value, list):
        out = []
        for item in value:
            if isinstance(item, dict):
                v = item.get("value")
                if v:
                    out.append(v)
            elif isinstance(item, str):
                out.append(item)
        return out
    return []


def _dict_field_value(d: dict) -> Optional[str]:
    """Значение из {'value': X} / {'name': X} по наличию ключа, а не истинности.

    ``0`` и ``""`` — валидные значения (например, фактический Cycle Time = 0),
    их нельзя терять из-за ``or`` — иначе метрика молча посчитает «нет данных».
    """
    if "value" in d and d["value"] is not None:
        return str(d["value"])
    if "name" in d and d["name"] is not None:
        return str(d["name"])
    return None


def _extract_single_value(extra: dict, field_id: Optional[str]) -> Optional[str]:
    """Одно значение select-поля Jira. Три формы: {'value': X}, [{'value': X}], 'X'."""
    if not field_id:
        return None
    raw = extra.get(field_id)
    if raw is None:
        return None
    if isinstance(raw, dict):
        return _dict_field_value(raw)
    if isinstance(raw, list):
        if not raw:
            return None
        first = raw[0]
        return _dict_field_value(first) if isinstance(first, dict) else str(first)
    return str(raw)


def _extract_link_pairs(raw_links: list) -> list[tuple[str, str]]:
    """Извлечь (тип связи, jira_issue_id цели) из сырого ``issuelinks``, без дублей.

    Jira отдаёт обе стороны связи одного типа с одинаковым ``type.name``
    (например обе стороны «Relates» между A и B) — без дедупликации внутри
    одной задачи это даст два одинаковых (source, target, type) и упадёт на
    уникальном ограничении ``uq_issue_link`` при записи.
    """
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    for link in raw_links or []:
        link_type = (link.get("type") or {}).get("name") or "Relates"
        other = link.get("outwardIssue") or link.get("inwardIssue")
        if not other:
            continue
        key = (link_type, str(other.get("id")))
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    return pairs


def _flush_pending_issue_links(
    db: Session,
    pending: dict[str, list[tuple[str, str]]],
    batch_size: int = 500,
) -> int:
    """Записать связи задач пачками вместо N+1 запросов на связь.

    ``pending`` — ``{source_issue_id: [(link_type, target_jira_issue_id), ...]}``.
    Пустой список для источника — тоже валидный элемент: значит, что все
    связи задачи сняты в Jira, и локальные строки надо удалить (иначе
    отвязанный баг продолжит бессрочно считаться против аналитика).

    На пачку источников — один SELECT (резолюция целей через ``IN``), один
    DELETE (снос прежних связей через ``IN``) и один commit. Повторный
    источник в той же пачке (Jira может отдать задачу дважды при пагинации)
    дедуплицируется через ``set`` перед вставкой.
    """
    if not pending:
        return 0

    source_ids = list(pending.keys())
    processed = 0
    for i in range(0, len(source_ids), batch_size):
        chunk = source_ids[i:i + batch_size]

        target_jira_ids = {
            target_id
            for source_id in chunk
            for _, target_id in pending[source_id]
        }
        target_local_id_by_jira_id: dict[str, str] = {}
        if target_jira_ids:
            rows = (
                db.query(Issue.jira_issue_id, Issue.id)
                .filter(Issue.jira_issue_id.in_(list(target_jira_ids)))
                .all()
            )
            target_local_id_by_jira_id = dict(rows)

        db.query(IssueLink).filter(
            IssueLink.source_issue_id.in_(chunk)
        ).delete(synchronize_session=False)

        for source_id in chunk:
            for link_type, target_jira_id in set(pending[source_id]):
                target_local_id = target_local_id_by_jira_id.get(target_jira_id)
                if target_local_id is None:
                    continue
                db.add(IssueLink(
                    source_issue_id=source_id,
                    target_issue_id=target_local_id,
                    link_type=link_type,
                ))
            processed += 1

        db.commit()

    return processed


def _extract_text_field(extra: dict, field_id: str) -> Optional[str]:
    """Достать text/ADF-значение кастомного поля из `_extra`.

    Поддерживает форматы:
    - plain string: "текст"
    - ADF doc: {type: "doc", content: [{type: "paragraph", content: [{type: "text", text: "..."}]}]}
    """
    if not field_id:
        return None
    value = extra.get(field_id)
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict) and value.get("type") == "doc":
        return _adf_to_text(value).strip() or None
    return None


def _extract_sprints(extra: dict, field_id: Optional[str]) -> tuple[Optional[str], list[str]]:
    """Спринты задачи: (последний, все имена в хронологическом порядке).

    Поле Jira Software отдаёт список объектов со статусом (``active`` /
    ``closed`` / ``future``) и датой старта. Последним считаем активный
    спринт, а если активного нет — самый поздний по дате начала.
    """
    if not field_id:
        return None, []
    raw = extra.get(field_id)
    if not isinstance(raw, list) or not raw:
        return None, []
    items: list[tuple[str, str, str]] = []  # (имя, состояние, дата старта)
    for entry in raw:
        if isinstance(entry, dict):
            name = entry.get("name")
            state = (entry.get("state") or "").lower()
            start = entry.get("startDate") or ""
        elif isinstance(entry, str):
            # Старый формат Jira — строка вида "...,name=Sprint 1,startDate=..."
            name = None
            state = ""
            start = ""
            for part in entry.split(","):
                key, _, value = part.partition("=")
                if key.strip().endswith("name"):
                    name = value
                elif key.strip().endswith("state"):
                    state = value.lower()
                elif key.strip().endswith("startDate"):
                    start = value
        else:
            continue
        if name:
            items.append((name, state, start))
    if not items:
        return None, []
    items.sort(key=lambda it: it[2] or "")
    names = [it[0] for it in items]
    active = [it for it in items if it[1] == "active"]
    last = active[-1][0] if active else names[-1]
    return last, names


def _extract_release(extra: dict) -> Optional[str]:
    """Релиз задачи — стандартное поле Jira «Версии исправления».

    ponytail: берём первую версию — в проекте у задачи она одна.
    """
    raw = extra.get("fixVersions")
    if not isinstance(raw, list):
        return None
    for entry in raw:
        if isinstance(entry, dict) and entry.get("name"):
            return entry["name"]
    return None


def _adf_to_text(node: dict) -> str:
    """Рекурсивный обход ADF дерева — конкатенация text-нод с переводами строк после параграфов."""
    if not isinstance(node, dict):
        return ""
    parts: list[str] = []
    if node.get("type") == "text":
        parts.append(node.get("text", ""))
    for child in node.get("content", []) or []:
        parts.append(_adf_to_text(child))
    text = "".join(parts)
    if node.get("type") in {"paragraph", "heading", "listItem", "bulletList", "orderedList"}:
        text += "\n"
    return text


def _parse_jira_datetime(raw: Optional[str]) -> Optional[datetime]:
    """Parse Jira timestamp (ISO 8601 with timezone, e.g. ``2026-04-17T10:48:33.357+0000``).

    Returns a naive UTC datetime for storage (SQLite has no timezone type).
    """
    if not raw:
        return None
    try:
        # Python 3.10 fromisoformat can't handle ±HHMM without colon — normalize.
        normalized = raw
        if len(raw) >= 5 and (raw[-5] in "+-") and raw[-3] != ":":
            normalized = raw[:-2] + ":" + raw[-2:]
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except (ValueError, TypeError):
        return None


# Статусы «задача на паузе»: время в них не считается сроком выполнения и
# вычитается из факта Cycle Time. «Hold» появился после переезда на Jira DC.
# ponytail: список зашит в код — справочник заводить незачем, пока пауз две.
PAUSED_STATUSES = ("Приостановлено", "Hold")


def _auto_archive_cancelled(issue: Issue) -> None:
    """Отменённая задача без явной категории сразу уходит в архив — PM не
    разбирает её вручную. Категорию, назначенную PM, не трогаем. Статусы
    отмены — общий список бэклога (там и «Won't Do» новой Jira)."""
    if is_cancel_like(issue) and issue.assigned_category is None:
        issue.assigned_category = "archive"
        issue.category = "archive"
        issue.include_in_analysis = False
        issue.category_verified = True


def paused_days_from_changes(
    changes: List[Tuple[str, str]],
    now: Optional[datetime] = None,
) -> float:
    """Сколько суток задача провела в статусах паузы.

    ``changes`` — история смен статуса ``(когда, новый статус)`` из Jira.
    Незакрытая пауза считается до ``now``. Результат округляется до целых
    суток: Jira отдаёт Cycle Time тоже целыми днями.
    """
    parsed = sorted(
        (when, status)
        for when, status in (
            (_parse_jira_datetime(raw), status) for raw, status in changes
        )
        if when is not None
    )
    total = 0.0
    started: Optional[datetime] = None
    for when, status in parsed:
        if started is not None:
            total += (when - started).total_seconds() / 86400
            started = None
        if status.strip() in PAUSED_STATUSES:
            started = when
    if started is not None:
        total += ((now or datetime.utcnow()) - started).total_seconds() / 86400
    return float(round(total))


def _drop_tz(dt: Optional[datetime]) -> Optional[datetime]:
    """Убрать таймзону, сохранив московские «настенные» часы.

    Колонки времени в схеме — без таймзоны. Облако присылало время с поясом
    учётки (+03:00), Jira DC — в UTC; база всегда хранила московские часы,
    поэтому приводим к ним. Без перевода ворклоги около полуночи уехали бы на
    соседний день, а срок внесения часов в KPI сдвинулся бы на 3 часа.
    Значение с зоной каждая БД записывает по-своему (PostgreSQL сдвигает к
    UTC), поэтому зону снимаем до записи.
    """
    if dt is None or dt.tzinfo is None:
        return dt
    return dt.astimezone(JIRA_WALL_CLOCK_TZ).replace(tzinfo=None)


def _parse_jira_date(raw: Optional[str]) -> Optional[datetime]:
    """Parse Jira plain date (e.g. ``2026-06-30``) into a naive midnight datetime."""
    if not raw:
        return None
    try:
        d = date.fromisoformat(raw)
        return datetime(d.year, d.month, d.day)
    except (ValueError, TypeError):
        return None


logger = logging.getLogger("jira_analytics.sync")

# Ворклогов в одной пачке записи: память не растёт с длиной периода — после
# переезда полный синк перечитывает сотни тысяч ворклогов.
WORKLOG_CHUNK = 1000
# Значений в одном IN (...): у SQLite предел на число параметров запроса.
IN_CHUNK = 500

# Сколько проектов одновременно читает загрузка задач: страницы с историей
# изменений тяжёлые для Jira DC — не нагружаем её всеми проектами сразу.
ISSUE_PRODUCERS = 3


def _in_chunks(values: Iterable[str], size: int = IN_CHUNK) -> Iterator[list[str]]:
    """Значения порциями для ``IN (...)``, не больше ``size`` в порции."""
    items = list(values)
    for start in range(0, len(items), size):
        yield items[start:start + size]


# Planned-effort custom-field AppSetting keys. Populated by admin in /settings.
# Extracted per-issue in _upsert_issue via Jira's ``_extra`` dict.
_PLANNED_NUMERIC_SETTING_KEYS = [
    "jira_planned_analyst_hours_field_id",
    "jira_planned_dev_hours_field_id",
    "jira_planned_qa_hours_field_id",
    "jira_planned_opo_hours_field_id",
    "jira_duration_analyst_field_id",
    "jira_duration_dev_field_id",
    "jira_duration_qa_field_id",
    "jira_duration_opo_field_id",
]
_PLANNED_STRING_SETTING_KEYS = [
    "jira_impact_field_id",
    "jira_risk_field_id",
]
_RATING_SETTING_KEYS = [
    "jira_rating_quality_field_id",
    "jira_rating_speed_field_id",
    "jira_rating_result_field_id",
]
_PLANNED_DATE_SETTING_KEYS = [
    "jira_planned_start_date_field_id",
    "jira_planned_end_date_field_id",
]
# KPI: окружение, подтип, тип затрат, фактический Cycle Time, продуктовое
# направление — сопоставляются в настройках тем же механизмом, что и
# оценки заказчика.
_KPI_FIELD_SETTING_KEYS = [
    "jira_environment_field_id",
    "jira_subtype_field_id",
    "jira_cost_type_field_id",
    "jira_cycle_time_field_id",
    "jira_direction_field_id",
    # Рабочий стол тимлида: «Разработчик» (поле-пользователь), «DEV est (ч)»
    # и «Спринт» (поле Jira Software со списком спринтов задачи).
    "jira_developer_field_id",
    "jira_dev_est_field_id",
    "jira_sprint_field_id",
]
# Иерархия Jira DC: задача → эпик («Ссылка на эпик»), эпик → инициатива
# («Parent Link»). Ключи входят в общий список, чтобы поля запрашивались в
# каждом чтении задач и попадали в ``_extra``.
_HIERARCHY_FIELD_SETTING_KEYS = [
    "jira_epic_link_field_id",
    "jira_parent_link_field_id",
]
_ALL_PLANNED_KEYS = (
    _PLANNED_NUMERIC_SETTING_KEYS
    + _PLANNED_STRING_SETTING_KEYS
    + _RATING_SETTING_KEYS
    + _PLANNED_DATE_SETTING_KEYS
    + _KPI_FIELD_SETTING_KEYS
    + _HIERARCHY_FIELD_SETTING_KEYS
)

#: Поля Jira Software / Advanced Roadmaps с фиксированным типом: id находим по
#: типу и кладём в настройки сами — сопоставлять их вручную не нужно.
AUTO_FIELD_TYPES: dict[str, str] = {
    "jira_sprint_field_id": "com.pyxis.greenhopper.jira:gh-sprint",
    "jira_epic_link_field_id": "com.pyxis.greenhopper.jira:gh-epic-link",
    "jira_parent_link_field_id": "com.atlassian.jpo:jpo-custom-field-parent",
}


def _to_float(raw: Any) -> Optional[float]:
    """Coerce a Jira-field value to float. Supports numbers, numeric strings
    with ``.`` or ``,`` decimal separator. Returns ``None`` for anything else,
    including NaN and infinity: часов таких не бывает, а PostgreSQL не примет
    их в JSONB кандидатов оценки."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        try:
            value = float(str(raw).replace(",", "."))
        except (TypeError, ValueError):
            return None
    return value if math.isfinite(value) else None


def _to_int_rating(raw: Any) -> Optional[int]:
    """Coerce Jira rating field (str/number/{value}) → int 1-5 или None."""
    if raw is None:
        return None
    try:
        if isinstance(raw, dict):
            raw = raw.get("value")
        val = int(float(str(raw)))
        return val if 1 <= val <= 5 else None
    except (TypeError, ValueError):
        return None


_LEVEL_MAP = {
    "high": "high", "высокий": "high", "critical": "high", "major": "high",
    "medium": "medium", "средний": "medium", "normal": "medium",
    "low": "low", "низкий": "low", "minor": "low", "trivial": "low",
}


def _normalize_level(raw: Any) -> Optional[str]:
    """Нормализует значение select-поля (impact / risk) к low|medium|high.

    Jira select-поля приходят либо как ``{"value": "...", "id": "..."}``,
    либо как plain string. Неизвестные значения → None.
    """
    if raw is None:
        return None
    value = raw.get("value") if isinstance(raw, dict) else raw
    if not isinstance(value, str):
        return None
    return _LEVEL_MAP.get(value.strip().lower())


def _extract_user_field(
    extra: dict, field_id: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    """Достаёт (key, displayName) из кастомного поля Jira DC типа user.

    Пустое поле, ненастроенный id или чужая форма значения → (None, None).
    """
    if not field_id:
        return None, None
    raw = (extra or {}).get(field_id)
    if not isinstance(raw, dict):
        return None, None
    return (raw.get("key") or None), (raw.get("displayName") or None)


def _author_as_user(author: JiraUserSchema) -> JiraUserSchema:
    """Автор ворклога/комментария как пользователь Jira для upsert сотрудника.

    Активным считаем всегда, как и раньше: признак активности сотрудника
    пересчитывается отдельно (``/employees/recalc-active``). Аватар переносим,
    чтобы проход по ворклогам не стирал его у сотрудника.
    """
    return JiraUserSchema(
        key=author.jira_account_id,
        name=getattr(author, "name", None),
        displayName=author.display_name,
        emailAddress=getattr(author, "email", None),
        active=True,
        avatarUrls=getattr(author, "avatar_urls", None),
        deleted=getattr(author, "deleted", False),
    )


def _not_cloud_worklog() -> ColumnElement[bool]:
    """Условие «ворклог не облачный»: синк удаляет только такие.

    Облачные (id «cloud:…», сохранены при переезде у задач без пары в новой
    Jira) из Jira больше не придут — удаление по окну дат или по «нет в
    ответе Jira» потеряло бы их навсегда.
    """
    return ~Worklog.jira_worklog_id.startswith(CLOUD_PREFIX)


def _worklog_data(jira_worklog: JiraWorklogSchema, issue_id: str, employee_id: str) -> dict:
    """Колонки ворклога в базе по ответу Jira."""
    return {
        "jira_worklog_id": jira_worklog.id,
        "started_at": _drop_tz(jira_worklog.started_datetime),
        "jira_created_at": _drop_tz(jira_worklog.created_datetime),
        "hours": jira_worklog.hours,
        "time_spent_seconds": jira_worklog.timeSpentSeconds,
        "comment_text": jira_worklog.comment_text,
        "issue_id": issue_id,
        "employee_id": employee_id,
        "synced_at": datetime.utcnow(),
    }


def _parent_key_of(fields: Any, planned_ids: dict[str, Optional[str]]) -> Optional[str]:
    """Ключ родителя задачи в Jira DC.

    Подзадача ссылается на родителя полем ``parent``; задача на эпик —
    «Ссылкой на эпик»; эпик на инициативу — «Parent Link». Обе ссылки в DC
    приходят строкой-ключом. ``planned_ids`` — значения настроек
    (``_resolve_planned_field_ids``).
    """
    if fields.parent_key:
        return fields.parent_key
    extra = getattr(fields, "_extra", None) or {}
    for setting_key in _HIERARCHY_FIELD_SETTING_KEYS:
        field_id = planned_ids.get(setting_key)
        value = extra.get(field_id) if field_id else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _apply_plan_sources(
    issue: "Issue", extra: dict, planned_ids: dict[str, Optional[str]]
) -> dict[str, Optional[float]]:
    """Собрать кандидатов по ролям, сохранить их в задаче и вернуть
    действующие Jira-значения {role: часы} для ``_record_plan_changes``.

    Спор без действующего выбора даёт первого кандидата по настройке.
    Выбор, чей отпечаток разошёлся с кандидатами, удаляется: иначе возврат
    значений в Jira к прежним молча «решил» бы спор старым выбором.
    """
    old_choice = issue.planned_hours_choice or {}
    choice: dict[str, Any] = {}
    sources: dict[str, list] = {}
    values: dict[str, Optional[float]] = {}
    for role, key in ROLE_SETTING_KEYS.items():
        specs = parse_field_setting(planned_ids.get(key))
        raw = {s.field_id: _to_float(extra.get(s.field_id)) for s in specs}
        cands = build_candidates(specs, raw)
        role_choice = old_choice.get(role)
        if role_choice and role_choice.get("fingerprint") == fingerprint(cands):
            choice[role] = role_choice
        values[role] = resolve_role(cands, choice.get(role)).value
        if cands:
            sources[role] = candidates_to_json(cands)
    new_sources = sources or None
    if issue.planned_hours_sources != new_sources:
        issue.planned_hours_sources = new_sources
    new_choice = choice or None
    if issue.planned_hours_choice != new_choice:
        issue.planned_hours_choice = new_choice
    return values


def _record_plan_changes(db: Session, issue: "Issue", new_values: dict) -> None:
    """Сравнивает каждое значение из new_values со старым _jira; обновляет _jira
    и пишет audit-запись если значение изменилось.

    new_values: {analyst|dev|qa|opo: Optional[float]} — из Jira.

    Поведение:
    - new == old _jira → no-op.
    - new ≠ old _jira, _manual пуст → source='jira_sync', обновить _jira.
    - new ≠ old _jira, _manual задан → source='jira_sync_conflict', обновить _jira
      (PM решит конфликт через resolve-conflict endpoint).
    """
    from app.models import PlanAudit

    for role in ("analyst", "dev", "qa", "opo"):
        new = new_values.get(role)
        field_jira = f"planned_{role}_hours_jira"
        field_manual = f"planned_{role}_hours_manual"
        old_jira = getattr(issue, field_jira)
        if new == old_jira:
            continue
        has_manual = getattr(issue, field_manual) is not None
        source = "jira_sync_conflict" if has_manual else "jira_sync"
        db.add(PlanAudit(
            issue_id=issue.id, role=role,
            value_before=old_jira, value_after=new,
            source=source, user_id=None,
            comment=None,
            created_at=datetime.utcnow(),
        ))
        setattr(issue, field_jira, new)


# Sentinel, чтобы отличать «поле не передано» от «поле передано с пустым значением».
# None как «пусто» теперь валидный сигнал «очистить в БД».
_UNSET: Any = object()


@dataclass
class ReloadStats:
    """Результат жёсткой перезагрузки worklog'ов по дате начала."""

    deleted: int = 0
    issues_scanned: int = 0
    worklogs_inserted: int = 0


@dataclass
class UpdateStats:
    """Результат мягкого обновления ворклогов (без удаления).

    ``bucket_a_*`` — проход по всем issue с ``updated >= since``.
    ``bucket_b_*`` — проход по ворклогам сотрудников выбранных команд
    (включая задачи вне scope, которые создаются с ``out_of_scope=True``).
    ``touched_issue_keys`` — все Jira-ключи задач, по которым были обновлены
    ворклоги (из обоих вёдер). Используется в team-mode pipeline для
    последующего refresh метаданных задач.
    """

    bucket_a_issues_scanned: int = 0
    bucket_a_worklogs_upserted: int = 0
    bucket_a_worklogs_deleted: int = 0
    bucket_b_issues_scanned: int = 0
    bucket_b_worklogs_upserted: int = 0
    bucket_b_worklogs_deleted: int = 0
    bucket_b_out_of_scope_created: int = 0
    touched_issue_keys: "set[str]" = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.touched_issue_keys is None:
            self.touched_issue_keys = set()

    @property
    def worklogs_upserted(self) -> int:
        return self.bucket_a_worklogs_upserted + self.bucket_b_worklogs_upserted

    @property
    def worklogs_deleted(self) -> int:
        return self.bucket_a_worklogs_deleted + self.bucket_b_worklogs_deleted

    @property
    def deleted(self) -> int:
        # Совместимость с SSE-обёрткой; теперь возвращает реальное число удалённых.
        return self.worklogs_deleted


class SyncStats:
    """Statistics for a sync operation."""
    
    def __init__(self):
        self.projects_synced = 0
        self.projects_created = 0
        self.issues_synced = 0
        self.issues_created = 0
        self.worklogs_synced = 0
        self.worklogs_created = 0
        self.comments_synced = 0
        self.comments_created = 0
        self.employees_synced = 0
        self.employees_created = 0
        self.errors: List[str] = []
        self.touched_issue_keys: set[str] = set()
        self.started_at = datetime.utcnow()
        self.finished_at: Optional[datetime] = None
    
    def finish(self):
        self.finished_at = datetime.utcnow()
    
    @property
    def duration_seconds(self) -> float:
        end = self.finished_at or datetime.utcnow()
        return (end - self.started_at).total_seconds()
    
    def to_dict(self) -> dict:
        return {
            "projects": {"synced": self.projects_synced, "created": self.projects_created},
            "issues": {"synced": self.issues_synced, "created": self.issues_created},
            "worklogs": {"synced": self.worklogs_synced, "created": self.worklogs_created},
            "comments": {"synced": self.comments_synced, "created": self.comments_created},
            "employees": {"synced": self.employees_synced, "created": self.employees_created},
            "errors": self.errors,
            "duration_seconds": self.duration_seconds,
        }


#: Сколько синк ждёт строку, занятую другим (Postgres). Синк работает в цикле
#: обработки запросов: пока он ждёт, стоит весь сервис — ждать коротко.
SYNC_LOCK_TIMEOUT = "2s"


def _short_lock_wait_on_loop(db: Session) -> None:
    """Короткий предел ожидания блокировки для сессии синка — на каждую транзакцию."""
    if db.get_bind().dialect.name != "postgresql":
        return

    @event.listens_for(db, "after_begin")
    def _set_lock_timeout(session, transaction, connection) -> None:
        connection.exec_driver_sql(f"SET LOCAL lock_timeout = '{SYNC_LOCK_TIMEOUT}'")


class SyncService:
    """Service for synchronizing Jira data to local database.
    
    Handles:
    - Incremental sync using SyncState cursors
    - Dependency ordering (employees -> projects -> issues -> worklogs)
    - Upsert logic for all entities
    """

    #: id статуса → ключ категории (``GET /status``); грузится раз за проход.
    #: Атрибут класса: часть тестов создаёт сервис через ``__new__``.
    _status_categories: Optional[dict[str, str]] = None
    #: Предупреждение «нет „Ссылки на эпик"» уже записано в этом проходе.
    _epic_link_warned: bool = False

    def __init__(
        self,
        db: Session,
        jira_client: JiraClient,
        cancel_check: Optional[Callable[[], Awaitable[bool]]] = None,
    ):
        # Единая точка: каждый пишущий путь синка создаёт SyncService. Пока
        # база не переведена на id новой Jira, синк перезаписал бы чужие строки.
        ensure_sync_allowed(db)
        self.db = db
        self.jira = jira_client
        # Перед каждым запросом к Jira — закрепить записанное. Иначе строки
        # порции остаются заблокированными на всё ожидание сети (с повторами —
        # минуты), и правка тех же задач ждёт синк. 23.10.2026 так встал прод.
        jira_client.before_request = db.commit
        _short_lock_wait_on_loop(db)
        self.stats = SyncStats()
        # Коллбек проверки отмены от клиента (например request.is_disconnected
        # для HTTP-эндпоинтов). Если None — синк работает без возможности отмены.
        self._cancel_check = cancel_check

        # Initialize repositories
        self.employee_repo = BaseRepository(Employee, db)
        self.project_repo = BaseRepository(Project, db)
        self.issue_repo = BaseRepository(Issue, db)
        self.worklog_repo = BaseRepository(Worklog, db)
        self.comment_repo = BaseRepository(Comment, db)
        self.sync_state_repo = BaseRepository(SyncState, db)
        self.scope_project_repo = BaseRepository(ScopeProject, db)

    #: Учётки слитых карточек → сотрудник; читаются один раз за запуск.
    _aliases: Optional[dict[str, Employee]] = None

    def _alias_target(self, jira_account_id: Optional[str]) -> Optional[Employee]:
        """Сотрудник, в которого влита карточка этой учётки (объединение двойников)."""
        if self._aliases is None:
            self._aliases = {
                alias: employee
                for alias, employee in self.db.query(EmployeeAccountAlias.jira_account_id, Employee)
                .join(Employee, Employee.id == EmployeeAccountAlias.employee_id)
            }
        return self._aliases.get(jira_account_id) if jira_account_id else None

    def _canonical_account(self, jira_account_id: Optional[str]) -> Optional[str]:
        """Учётка слитой карточки → учётка сотрудника, в которого её влили."""
        target = self._alias_target(jira_account_id)
        return target.jira_account_id if target is not None else jira_account_id

    async def _check_cancelled(self) -> None:
        """Опрос отмены. Если клиент отвалился — поднимает CancelledError.

        Вставляется в горячие циклы (между страницами Jira, между issue'ами при
        обходе ворклогов/комментов). Обработанные до отмены данные остаются в
        БД — инкрементальный синк итак коммитит прогресс постранично.
        """
        if self._cancel_check is None:
            return
        if await self._cancel_check():
            logger.info("Sync cancelled by client")
            raise asyncio.CancelledError("client disconnected")
    
    def _get_scope_project_keys(self) -> List[str]:
        """Получить список разрешённых ключей проектов из scope_projects.

        Если scope не настроен, возвращает пустой список.
        """
        scope_projects = self.scope_project_repo.get_all(limit=1000)
        return [
            sp.jira_project_key
            for sp in scope_projects
            if sp.is_enabled
        ]

    def _get_sync_state(self, entity_name: str, scope: str = "") -> Optional[SyncState]:
        """Get sync state for ``(entity_name, scope)``.

        ``scope=""`` is the global cursor (the old pre-013 behaviour).
        Non-empty ``scope`` indicates a per-team (or other discriminator)
        cursor — e.g. ``scope="Team X"``.
        """
        from sqlalchemy import select
        stmt = select(SyncState).where(
            SyncState.entity_name == entity_name,
            SyncState.scope == scope,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def _get_setting(self, key: str) -> Optional[str]:
        """Прочитать значение из AppSetting."""
        row = self.db.query(AppSetting).filter(AppSetting.key == key).first()
        return row.value if row else None

    def _configured_planned_field_ids(self) -> List[str]:
        """Список настроенных (непустых) customfield IDs для полей плановых
        трудозатрат, duration, impact, risk.

        Используется для расширения ``fields=`` параметра в запросах к Jira,
        чтобы эти поля реально возвращались в ответе и попадали в ``_extra``.
        """
        # «Версии исправления» — стандартное поле, сопоставлять его в настройках
        # не нужно, но в ответе оно приходит только если запрошено явно.
        ids: list[str] = ["fixVersions"]
        seen: set[str] = {"fixVersions"}
        for key in _ALL_PLANNED_KEYS:
            raw = self._get_setting(key)
            if key in PLAN_HOURS_SETTING_KEYS:
                # Плановые часы: в настройке список полей (или старая строка).
                fids = [s.field_id for s in parse_field_setting(raw)]
            else:
                fids = [raw] if raw else []
            for fid in fids:
                if fid not in seen:
                    ids.append(fid)
                    seen.add(fid)
        return ids

    async def _ensure_auto_field_ids(self) -> None:
        """Найти «Спринт», «Ссылку на эпик» и «Parent Link», если их нет в настройках.

        Тип у этих полей фиксированный, поэтому ищем по типу и сохраняем;
        уже заданное значение (в том числе руками) не трогаем.
        """
        missing = {
            key: field_type for key, field_type in AUTO_FIELD_TYPES.items()
            if not self._get_setting(key)
        }
        if not missing:
            return
        try:
            fields = await self.jira.get_fields()
        except Exception as exc:  # связь с Jira не настроена — не мешаем синку
            logger.warning(
                "Не удалось найти поля Jira по типу (%s): %s", ", ".join(missing), exc,
            )
            fields = []
        found: dict[str, str] = {}
        for field in fields or []:
            if not isinstance(field, dict):
                continue
            field_type = (field.get("schema") or {}).get("custom")
            for key, wanted in missing.items():
                if field_type == wanted and key not in found:
                    found[key] = field["id"]
        for key, field_id in found.items():
            row = self.db.query(AppSetting).filter(AppSetting.key == key).first()
            if row is None:
                self.db.add(AppSetting(key=key, value=field_id))
            else:
                row.value = field_id
            logger.info("Jira field discovered: %s = %s", key, field_id)
        if found:
            self.db.commit()
        epic_key = "jira_epic_link_field_id"
        if epic_key in missing and epic_key not in found and not self._epic_link_warned:
            self._epic_link_warned = True
            logger.warning(
                "Поле «Ссылка на эпик» в Jira не найдено — задачи не будут "
                "привязаны к своим эпикам"
            )

    def _resolve_planned_field_ids(self) -> dict[str, Optional[str]]:
        """Резолвит все planned-effort / impact / risk AppSetting ключи один
        раз в начале sync-run, чтобы передавать в ``_upsert_issue`` без N+1.
        """
        return {k: self._get_setting(k) for k in _ALL_PLANNED_KEYS}

    async def _ensure_status_categories(self) -> None:
        """Справочник «статус → категория» для расчёта «статус изменён» из истории."""
        if self._status_categories is not None:
            return
        try:
            statuses = await self.jira.get_statuses()
        except Exception:
            logger.warning("Справочник статусов Jira недоступен — любая смена статуса "
                           "считается сменой категории")
            statuses = []
        categories: dict[str, str] = {}
        for status in statuses or []:
            if not isinstance(status, dict):
                continue
            category = status.get("statusCategory")
            if status.get("id") and isinstance(category, dict) and category.get("key"):
                categories[str(status["id"])] = category["key"]
        self._status_categories = categories

    async def _complete_changelog(self, jira_issue: JiraIssueSchema) -> None:
        """Оставить в истории задачи только смены статуса и дочитать её, если
        поиск отдал историю не целиком.

        Сколько записей истории Jira DC кладёт в ответ поиска, не проверено:
        по обрывку «статус изменён» и дни паузы посчитались бы неверно. Не
        удалось дочитать — обрывок остаётся, и по нему ``_upsert_issue`` и
        ``sync_paused_days`` не трогают сохранённые значения. Ошибка Jira по
        одной задаче (задачи нет, запрос отклонён, не дождались ответа — у
        задачи огромная история) — то же самое: этап идёт дальше. Нет
        доступа, лимит запросов, нет связи — сбой всего этапа.
        """
        jira_issue.changelog = status_only(jira_issue.changelog)
        if is_complete(jira_issue.changelog):
            return
        try:
            full = status_only(await self.jira.get_issue_changelog(jira_issue.key))
        except JiraTimeoutError as exc:
            logger.warning("Историю изменений задачи %s Jira не отдала вовремя: %s", jira_issue.key, exc)
            full = None
        except (JiraAuthError, JiraRateLimitError, JiraNetworkError):
            raise
        except JiraClientError as exc:
            logger.warning(
                "Историю изменений задачи %s прочитать не удалось: %s", jira_issue.key, exc,
            )
            full = None
        if isinstance(full, dict) and full.get("histories"):
            jira_issue.changelog = full
        if not is_complete(jira_issue.changelog):
            logger.warning(
                "История изменений задачи %s получена не целиком — «статус изменён» "
                "и дни паузы оставлены прежними", jira_issue.key,
            )

    def _update_sync_state(
        self,
        entity_name: str,
        last_success: Optional[datetime],
        cursor: Optional[str] = None,
        error: Optional[str] = None,
        scope: str = "",
    ):
        """Update or create sync state row for ``(entity_name, scope)``."""
        state = self._get_sync_state(entity_name, scope)
        data = {
            "entity_name": entity_name,
            "scope": scope,
            "last_success_at": last_success,
            "cursor_value": cursor,
            "last_error": error,
        }
        if state:
            self.sync_state_repo.update(state, data)
        else:
            self.sync_state_repo.create(data)
    
    # === Employee sync ===
    
    def _upsert_employee(self, jira_user: JiraUserSchema) -> Tuple[Employee, bool]:
        """Upsert employee from Jira user (identity — DC ``key``, login refreshed)."""
        target = self._alias_target(jira_user.jira_account_id)
        if target is not None:
            # Учётка слитой карточки: имя и логин старой учётки правильному не пишем.
            return target, False
        if jira_user.deleted:
            # Удалённый в Jira: ни имени, ни почты — у известного сотрудника ничего не затираем.
            existing = self.employee_repo.get_by_field("jira_account_id", jira_user.jira_account_id)
            if existing is not None:
                return existing, False
        data = {
            "jira_account_id": jira_user.jira_account_id,
            "display_name": jira_user.display_name,
            "email": jira_user.email,
            "is_active": jira_user.is_active,
            "avatar_url": jira_user.avatar_url,
            "synced_at": datetime.utcnow(),
        }
        if jira_user.name:
            data["jira_username"] = jira_user.name
        return self.employee_repo.upsert_by_field(
            "jira_account_id",
            jira_user.jira_account_id,
            data,
        )
    
    def _ensure_employee(self, jira_user: JiraUserSchema) -> Employee:
        """Ensure employee exists, create if not."""
        employee, created = self._upsert_employee(jira_user)
        if created:
            self.stats.employees_created += 1
        self.stats.employees_synced += 1
        return employee

    def _ensure_employee_cached(
        self,
        jira_user: JiraUserSchema,
        cache: dict[str, Employee],
    ) -> Employee:
        """Cached _ensure_employee: пропускает upsert если employee уже виден
        в этом sync-run. Используется в hot loops где у одного автора десятки
        тысяч записей (issues creator / worklog author).

        Trade-off: пропущенный upsert не обновит ``synced_at`` /
        ``display_name`` / ``avatar_url`` если они изменились в Jira между
        начальной загрузкой кэша и итерацией. Это приемлемо — данные
        обновятся на следующем sync.
        """
        eid = jira_user.jira_account_id
        cached = cache.get(eid)
        if cached is not None:
            # Логин дешевле сверить, чем потерять: по нему ведро B ищет списания.
            # Карточка под чужой (слитой) учёткой свой логин сохраняет.
            if (
                jira_user.name and cached.jira_account_id == eid
                and cached.jira_username != jira_user.name
            ):
                cached.jira_username = jira_user.name
            return cached
        employee = self._ensure_employee(jira_user)
        cache[eid] = employee
        return employee
    
    # === Project sync ===
    
    def _upsert_project(self, jira_project: JiraProjectSchema) -> Tuple[Project, bool]:
        """Upsert project from Jira."""
        data = {
            "jira_project_id": jira_project.id,
            "key": jira_project.key,
            "name": jira_project.name,
            "description": jira_project.description,
            "project_type": jira_project.projectTypeKey,
            "synced_at": datetime.utcnow(),
        }
        return self.project_repo.upsert_by_field(
            "jira_project_id",
            jira_project.id,
            data,
        )
    
    async def sync_projects(self) -> int:
        """Синхронизация проектов из Jira.

        Загружает только проекты, включённые в scope_projects.
        Если scope не настроен — загружает все проекты.
        """
        logger.info("Starting projects sync...")
        count = 0
        scope_keys = self._get_scope_project_keys()

        async for jira_project in self.jira.iter_projects():
            await self._check_cancelled()
            # Фильтрация по scope: пропускаем проекты вне scope
            if scope_keys and jira_project.key not in scope_keys:
                continue

            project, created = self._upsert_project(jira_project)
            if created:
                self.stats.projects_created += 1
            self.stats.projects_synced += 1
            count += 1

            if count % 10 == 0:
                logger.debug(f"Synced {count} projects...")

        self._update_sync_state("projects", datetime.utcnow())
        self.db.commit()

        logger.info(f"Projects sync complete: {count} synced, {self.stats.projects_created} created")
        return count
    
    # === Issue sync ===
    
    def _get_project_by_jira_id(self, jira_project_id: str) -> Optional[Project]:
        """Get local project by Jira project ID."""
        return self.project_repo.get_by_field("jira_project_id", jira_project_id)
    
    def _get_issue_by_jira_id(self, jira_issue_id: str) -> Optional[Issue]:
        """Get local issue by Jira issue ID."""
        return self.issue_repo.get_by_field("jira_issue_id", jira_issue_id)
    
    def _switch_off_new_service_epic(
        self,
        issue_id: str,
        before: tuple[Optional[str], Optional[str], bool],
        after: tuple[Optional[str], Optional[str], bool],
    ) -> None:
        """Задача стала служебным эпиком (Дискавери внутри RFA) — вне плана."""

        def _key(project_id: Optional[str]) -> str:
            project = self.db.get(Project, project_id) if project_id else None
            return project.key if project is not None else ""

        switch_off_if_became_service_epic(
            self.db,
            issue_id,
            (_key(before[0]), before[1] or "", before[2]),
            (_key(after[0]), after[1] or "", after[2]),
        )

    def _upsert_issue(
        self,
        jira_issue: JiraIssueSchema,
        project_id: str,
        parent_id: Optional[str] = None,
        team: Any = _UNSET,
        participating_teams: Any = _UNSET,
        goals: Any = _UNSET,
        goal_text: Any = _UNSET,
        current_behavior: Any = _UNSET,
        planned_field_ids: Optional[dict[str, Optional[str]]] = None,
    ) -> Tuple[Issue, bool]:
        """Upsert issue from Jira.

        ``team`` / ``participating_teams`` / ``goals`` принимают ``_UNSET``
        чтобы означать «колонку не трогать». Явный ``None`` / ``[]`` / ``""``
        от вызывающего — это «очистить значение в БД» (когда поле
        очищено в Jira).

        ``planned_field_ids`` — pre-resolved mapping из `_ALL_PLANNED_KEYS` в
        значения AppSetting, передаётся из вызывающего sync-метода чтобы
        избежать N+1 SELECT'ов на каждой задаче. Если ``None`` — резолвим
        inline (fallback для обратной совместимости).
        """
        status_category = None
        if jira_issue.fields.status.statusCategory:
            status_category = jira_issue.fields.status.statusCategory.get("key")
        data = {
            "jira_issue_id": jira_issue.id,
            "key": jira_issue.key,
            "summary": jira_issue.fields.summary,
            "description": jira_issue.fields.description_text,
            "issue_type": jira_issue.fields.issuetype.name,
            "status": jira_issue.fields.status.name,
            "status_category": status_category,
            "priority": jira_issue.fields.priority.name if jira_issue.fields.priority else None,
            "project_id": project_id,
            "parent_id": parent_id,
            "jira_updated_at": _parse_jira_datetime(jira_issue.fields.updated),
            "due_date": _parse_jira_date(jira_issue.fields.duedate),
            "resolution": (
                jira_issue.fields.resolution.get("name")
                if jira_issue.fields.resolution else None
            ),
            "resolved_at": _parse_jira_datetime(jira_issue.fields.resolutiondate),
            "jira_created_at": _parse_jira_datetime(jira_issue.fields.created),
            "synced_at": datetime.utcnow(),
        }
        # В DC нет statuscategorychangedate: последняя смена категории
        # статуса по истории, а если её не было — дата создания задачи.
        # Неполная история (дочитать не удалось) — сохранённое значение не трогаем.
        if is_complete(jira_issue.changelog):
            data["status_changed_at"] = _parse_jira_datetime(
                category_changed_at(jira_issue.changelog, self._status_categories)
                or jira_issue.fields.created
            )
        if team is not _UNSET:
            data["team"] = team
        if participating_teams is not _UNSET:
            data["participating_teams"] = json.dumps(
                participating_teams or [], ensure_ascii=False
            )
        if goals is not _UNSET:
            data["goals"] = goals
        if goal_text is not _UNSET:
            data["goal_text"] = goal_text
        if current_behavior is not _UNSET:
            data["current_behavior"] = current_behavior

        # Planned effort / impact / risk — extract from _extra if the matching
        # AppSetting field id is configured. Empty or unset ids → no-op (NULL).
        extra = getattr(jira_issue.fields, "_extra", None) or {}
        if planned_field_ids is None:
            # Fallback: резолвим per-issue (медленно — N+1). Основные sync-методы
            # должны передавать pre-resolved dict.
            planned_ids = {k: self._get_setting(k) for k in _ALL_PLANNED_KEYS}
        else:
            planned_ids = planned_field_ids

        def _fld_float(key: str) -> Optional[float]:
            fid = planned_ids.get(key)
            if not fid:
                return None
            return _to_float(extra.get(fid))

        def _fld_level(key: str) -> Optional[str]:
            fid = planned_ids.get(key)
            if not fid:
                return None
            return _normalize_level(extra.get(fid))

        data["assignee_display_name"] = (
            jira_issue.fields.assignee.display_name
            if jira_issue.fields.assignee else None
        )
        data["assignee_account_id"] = self._canonical_account(
            jira_issue.fields.assignee.jira_account_id
            if jira_issue.fields.assignee else None
        )
        # «Автор» задачи для KPI — reporter (его в Jira можно переназначить),
        # creator оставлен запасным вариантом: у задач, заведённых
        # автоматикой, creator — робот, а reporter — живой сотрудник.
        _author = jira_issue.fields.reporter or jira_issue.fields.creator
        data["reporter_account_id"] = self._canonical_account(
            _author.jira_account_id if _author else None
        )
        data["reporter_display_name"] = _author.display_name if _author else None

        data["duration_analyst_days"] = _fld_float("jira_duration_analyst_field_id")
        data["duration_dev_days"] = _fld_float("jira_duration_dev_field_id")
        data["duration_qa_days"] = _fld_float("jira_duration_qa_field_id")
        data["duration_launch_days"] = _fld_float("jira_duration_opo_field_id")
        data["impact"] = _fld_level("jira_impact_field_id")
        data["risk"] = _fld_level("jira_risk_field_id")

        # KPI: окружение, подтип, тип затрат, направление, фактический Cycle Time
        data["environment"] = _extract_single_value(extra, planned_ids.get("jira_environment_field_id"))
        data["subtype"] = _extract_single_value(extra, planned_ids.get("jira_subtype_field_id"))
        data["cost_type"] = _extract_single_value(extra, planned_ids.get("jira_cost_type_field_id"))
        data["direction"] = _extract_single_value(extra, planned_ids.get("jira_direction_field_id"))
        # Рабочий стол тимлида: разработчик задачи и оценка разработки
        _dev_account_id, _dev_display_name = _extract_user_field(
            extra, planned_ids.get("jira_developer_field_id")
        )
        data["developer_account_id"] = self._canonical_account(_dev_account_id)
        data["developer_display_name"] = _dev_display_name
        data["dev_est_hours"] = _fld_float("jira_dev_est_field_id")
        # Спринт и релиз — колонки и отборы на рабочем столе тимлида
        _sprint_last, _sprint_all = _extract_sprints(
            extra, planned_ids.get("jira_sprint_field_id")
        )
        data["sprint"] = _sprint_last
        data["sprints"] = (
            json.dumps(_sprint_all, ensure_ascii=False) if _sprint_all else None
        )
        data["release"] = _extract_release(extra)

        ct_raw = _extract_single_value(extra, planned_ids.get("jira_cycle_time_field_id"))
        try:
            data["cycle_time_fact"] = float(ct_raw) if ct_raw not in (None, "") else None
        except (TypeError, ValueError):
            data["cycle_time_fact"] = None

        # Customer ratings (1-5)
        for field_key, attr in (
            ("jira_rating_quality_field_id", "rating_quality"),
            ("jira_rating_speed_field_id", "rating_speed"),
            ("jira_rating_result_field_id", "rating_result"),
        ):
            fid = planned_ids.get(field_key)
            if not fid:
                continue
            data[attr] = _to_int_rating(extra.get(fid))

        # Plan dates
        for field_key, attr in (
            ("jira_planned_start_date_field_id", "planned_start_date"),
            ("jira_planned_end_date_field_id", "planned_end_date"),
        ):
            fid = planned_ids.get(field_key)
            if not fid:
                continue
            data[attr] = _parse_jira_date(extra.get(fid))

        existing = self.issue_repo.get_by_field("jira_issue_id", jira_issue.id)
        previous_team = existing.team if existing else None
        old_scope = (existing.issue_type, existing.team, existing.participating_teams) if existing else None
        before: Optional[tuple[Optional[str], Optional[str], bool]] = None
        if existing is not None:
            before = (existing.project_id, existing.issue_type, existing.parent_id is not None)
            issue, created = self.issue_repo.update(existing, data), False
        else:
            # Новая задача с неполной историей: сохранённого значения нет —
            # дата создания, а не пусто.
            data.setdefault("status_changed_at", data["jira_created_at"])
            issue, created = self.issue_repo.create(data), True
        _record_plan_changes(
            self.db, issue, _apply_plan_sources(issue, extra, planned_ids)
        )
        if before is not None:
            # Родитель может быть ещё не в базе (достраивается вторым проходом) —
            # наличие родителя берём по ключу из Jira.
            after = (
                project_id,
                issue.issue_type,
                parent_id is not None or bool(_parent_key_of(jira_issue.fields, planned_ids)),
            )
            if before != after:
                self._switch_off_new_service_epic(issue.id, before, after)
        if created:
            # Все новые задачи идут в «Стек задач к разбору».
            # require_child_verification на родителе — только UI-подсказка при
            # верификации; не влияет на попадание в стек при синке.
            issue.category_verified = False
        from app.services.stage_rules import on_import
        on_import(self.db, issue, previous_team)
        if old_scope and old_scope != (issue.issue_type, issue.team, issue.participating_teams):
            from app.services.stage_rules import EPICS
            self.db.flush()
            for epic in self.db.query(Issue).filter(Issue.parent_id==issue.id, Issue.issue_type.in_(EPICS)):
                on_import(self.db, epic, epic.team)
        _auto_archive_cancelled(issue)
        return issue, created
    
    async def sync_issues(
        self,
        project_keys: Optional[List[str]] = None,
        incremental: bool = True,
        since_override: Optional[date] = None,
        on_progress: Optional[Callable[["SyncStats", Optional[str]], Awaitable[None]]] = None,
    ) -> int:
        """Синхронизация задач из Jira.

        Если project_keys не передан, использует scope_projects.
        Если scope пуст, загружает все локальные проекты.

        ``since_override`` — явная дата отсечки «обновлено не раньше»;
        если задана, побеждает и отметку последней синхронизации, и
        ``incremental``. Используется ручным перечитыванием задач с
        произвольной даты (``POST /sync/issues/reload/stream``). Курсор
        ``sync_state`` в конце всё равно продвигается на текущее время —
        назад он не двигается ни при обычном синке, ни здесь.

        ``on_progress`` — коллбек прогресса; вызывается периодически с
        текущими ``self.stats`` и ключом последней обработанной задачи.
        """
        logger.info(f"Starting issues sync (incremental={incremental})...")

        # Get projects to sync: explicit keys > scope > all local
        if not project_keys:
            project_keys = self._get_scope_project_keys()

        if project_keys:
            projects = [
                self.project_repo.get_by_field("key", key)
                for key in project_keys
            ]
            projects = [p for p in projects if p]
        else:
            projects = self.project_repo.get_all(limit=1000)
        
        if not projects:
            logger.warning("No projects to sync")
            return 0

        keys = [p.key for p in projects]
        logger.info(f"Syncing issues for {len(keys)} projects: {keys[:5]}...")

        # Get last sync time for incremental
        since = None
        if since_override is not None:
            since = datetime.combine(since_override, datetime.min.time())
            logger.info(f"Issues reload override since {since}")
        elif incremental:
            state = self._get_sync_state("issues")
            if state and state.last_success_at:
                since = state.last_success_at
                logger.info(f"Incremental sync since {since}")

        # Read team/goals field IDs from AppSetting — if configured, request them from Jira
        await self._ensure_auto_field_ids()
        await self._ensure_status_categories()
        product_field_id = self._get_setting("jira_team_field_id")
        participating_field_id = self._get_setting("jira_participating_teams_field_id")
        goals_field_id = self._get_setting("jira_goals_field_id")
        goal_field_id = self._get_setting("jira_goal_field_id")
        behavior_field_id = self._get_setting("jira_current_behavior_field_id")
        extra_fields = [
            fid for fid in (
                product_field_id, participating_field_id, goals_field_id,
                goal_field_id, behavior_field_id,
            ) if fid
        ]
        # Also request planned-effort / impact / risk custom fields when configured.
        for fid in self._configured_planned_field_ids():
            if fid not in extra_fields:
                extra_fields.append(fid)
        # Resolve planned-effort AppSetting ids once, reuse for every issue.
        planned_field_ids = self._resolve_planned_field_ids()

        # Pre-load caches: устраняет N+1 SELECT в hot loop на 100k+ задач.
        # project_cache: 6 строк, employee_cache: ~500 строк (всего сотрудников),
        # issue_id_by_key: ~120k пар (key→id) ≈ 12MB на dict.
        project_cache: dict[str, Project] = {
            p.jira_project_id: p for p in projects
        }
        employee_cache: dict[str, Employee] = {
            e.jira_account_id: e for e in self.db.query(Employee).all()
        }
        issue_id_by_key: dict[str, str] = dict(
            self.db.query(Issue.key, Issue.id).all()
        )

        # Параллельная выкачка по проектам: страницы одного JQL читаются
        # последовательно (смещение за смещением), поэтому общий запрос
        # `project in (A,B,...)` гонит 1 страницу за раз × 1000+ страниц.
        # Расщепляем на N producer'ов (один на проект) → asyncio.Queue
        # → один consumer пишет в БД (Session не coroutine-safe).
        # На 6 проектах даёт ~5-6× ускорения сетевой части.
        # С историей изменений задача тяжелее — очередь короче (по истории в
        # очереди держим только смены статуса).
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)
        producer_errors: list[Exception] = []
        base_request_fields = [
            "summary", "description", "issuetype", "status",
            "priority", "project", "parent", "creator", "reporter",
            "assignee", "created", "updated",
            "duedate", "resolution", "resolutiondate",
            "issuelinks",
        ]
        request_fields = base_request_fields + list(extra_fields) if extra_fields else None
        # Jira DC — один сервер компании: тяжёлые страницы с историей шлём не
        # больше чем по ISSUE_PRODUCERS проектам сразу, остальные ждут очереди.
        producer_slots = asyncio.Semaphore(ISSUE_PRODUCERS)

        async def producer(project_key: str) -> None:
            try:
                jql = f"project = {jql_quote(project_key)}"
                if since:
                    jql += f' AND updated >= "{since.strftime("%Y-%m-%d %H:%M")}"'
                jql += " ORDER BY key ASC"
                async with producer_slots:
                    async for ji in self.jira.iter_issues(
                        jql=jql,
                        max_results=100,
                        fields=request_fields,
                        expand="changelog",
                    ):
                        ji.changelog = status_only(ji.changelog)
                        await queue.put(ji)
            except asyncio.CancelledError:
                # Чтение отменено — читателя очереди уже нет. Метку конца не
                # кладём: в полной очереди ожидание места было бы вечным.
                raise
            except Exception as exc:
                producer_errors.append(exc)
            await queue.put(None)  # sentinel per producer

        producers = [asyncio.create_task(producer(p.key)) for p in projects]
        sentinels_remaining = len(producers)

        count = 0
        unresolved_parents: List[Tuple[str, str]] = []
        pending_links: dict[str, list[tuple[str, str]]] = {}
        try:
            while sentinels_remaining > 0:
                if queue.empty():
                    # Ждём Jira (страница ещё не пришла) — не с открытой порцией.
                    self.db.commit()
                jira_issue = await queue.get()
                if jira_issue is None:
                    sentinels_remaining -= 1
                    continue
                await self._check_cancelled()

                project = project_cache.get(jira_issue.fields.project.id)
                if not project:
                    logger.warning(f"Project not found for issue {jira_issue.key}")
                    continue

                parent_id = None
                parent_key = _parent_key_of(jira_issue.fields, planned_field_ids)
                if parent_key:
                    parent_id = issue_id_by_key.get(parent_key)

                if jira_issue.fields.creator:
                    self._ensure_employee_cached(jira_issue.fields.creator, employee_cache)

                extra_kwargs: dict[str, Any] = {}
                if extra_fields:
                    extra = jira_issue.fields._extra
                    if product_field_id:
                        prod = _extract_team_values(extra, product_field_id)
                        extra_kwargs["team"] = prod[0] if prod else None
                    if participating_field_id:
                        extra_kwargs["participating_teams"] = _extract_team_values(
                            extra, participating_field_id
                        )
                    if goals_field_id:
                        goals_list = _extract_team_values(extra, goals_field_id)
                        extra_kwargs["goals"] = ", ".join(goals_list) if goals_list else ""
                    if goal_field_id:
                        extra_kwargs["goal_text"] = _extract_text_field(extra, goal_field_id)
                    if behavior_field_id:
                        extra_kwargs["current_behavior"] = _extract_text_field(extra, behavior_field_id)

                await self._complete_changelog(jira_issue)
                issue, created = self._upsert_issue(
                    jira_issue, project.id, parent_id,
                    planned_field_ids=planned_field_ids,
                    **extra_kwargs,
                )
                if created:
                    self.stats.issues_created += 1
                self.stats.issues_synced += 1
                self.stats.touched_issue_keys.add(jira_issue.key)
                issue_id_by_key[jira_issue.key] = issue.id
                count += 1

                if parent_key and parent_id is None:
                    unresolved_parents.append((issue.id, parent_key))

                # ``is not None`` — не ``truthy``: Jira присылает пустой список,
                # когда последнюю связь сняли, и это надо записать как удаление,
                # а не пропустить (см. _flush_pending_issue_links).
                if jira_issue.fields.issuelinks is not None:
                    pairs = _extract_link_pairs(jira_issue.fields.issuelinks)
                    pending_links.setdefault(issue.id, []).extend(pairs)

                if on_progress is not None and count % 100 == 0:
                    self.db.commit()  # отправка прогресса уступает цикл другим
                    await on_progress(self.stats, jira_issue.key)

                if count % 500 == 0:
                    logger.debug(f"Synced {count} issues...")
                    self.db.commit()
        except (asyncio.CancelledError, Exception):
            # Отменить producers если consumer упал / отменён
            for p in producers:
                if not p.done():
                    p.cancel()
            raise
        finally:
            await asyncio.gather(*producers, return_exceptions=True)

        if producer_errors:
            raise producer_errors[0]

        # Второй проход: теперь все эпики уже в базе, достроим parent_id
        # через cache (без N SELECT).
        if unresolved_parents:
            resolved = 0
            for child_id, parent_key in unresolved_parents:
                parent_id = issue_id_by_key.get(parent_key)
                if not parent_id:
                    continue
                child = self.issue_repo.get(child_id)
                if child and child.parent_id != parent_id:
                    child.parent_id = parent_id
                    from app.services.stage_rules import on_import
                    on_import(self.db, child, child.team)
                    resolved += 1
            if resolved:
                logger.info(f"Linked {resolved} issues to their parents in second pass")

        # Связи задач — тоже вторым проходом: цель связи может быть задачей,
        # ещё не сохранённой в момент обработки источника.
        linked_count = _flush_pending_issue_links(self.db, pending_links)
        if linked_count:
            logger.info(f"Synced issue links for {linked_count} issues")

        # Поля оценки поменяли, пока шёл проход: задачи прочитаны по старой
        # настройке. Курсор не двигаем — следующий синк перечитает все задачи
        # (иначе эта запись затёрла бы сброс курсора из настроек).
        fields_changed = self._plan_hours_fields_changed(planned_field_ids)
        self._update_sync_state("issues", None if fields_changed else datetime.utcnow())
        self.db.commit()

        logger.info(f"Issues sync complete: {count} synced, {self.stats.issues_created} created")
        return count

    def _plan_hours_fields_changed(self, used: dict[str, Optional[str]]) -> bool:
        """Поля оценки в базе отличаются от прочитанных в начале синка
        (сами поля, их вид или порядок; одни названия не в счёт).

        Читаем значения колонкой, а не объектом: объект из начала синка мог
        остаться в сессии со старым значением.
        """
        for key in PLAN_HOURS_SETTING_KEYS:
            now = self.db.query(AppSetting.value).filter(AppSetting.key == key).scalar()
            if field_layout(now) != field_layout(used.get(key)):
                return True
        return False

    async def clear_stale_developer_field(self) -> dict:
        """Обнулить поле «Разработчик» у задач, где его нет на карточке.

        Отдельный проход после задач: значение мёртвое, но приходит из Jira при
        каждом синке, поэтому чистка обязана идти следом. Подробности —
        в [stale_field_cleanup.py](stale_field_cleanup.py).
        """
        from app.services.stale_field_cleanup import clear_stale_developer_field

        return await clear_stale_developer_field(self.db, self.jira)

    async def sync_paused_days(
        self,
        project_keys: Optional[List[str]] = None,
        since: Optional[datetime] = None,
        incremental: bool = True,
    ) -> int:
        """Посчитать дни простоя в статусах паузы по истории статусов Jira.

        Отдельный проход после задач: JQL сужает выборку до задач, которые
        вообще бывали на паузе, история статусов приходит в том же поиске
        (``expand=changelog``).

        Курсор свой (``sync_state`` «paused_days»): первый запуск проходит по
        всей истории, дальше — только по задачам, изменившимся с прошлого раза.
        """
        if not project_keys:
            project_keys = self._get_scope_project_keys() or [
                p.key for p in self.project_repo.get_all(limit=1000)
            ]
        if not project_keys:
            return 0
        started_at = datetime.utcnow()
        if since is None and incremental:
            state = self._get_sync_state("paused_days")
            if state and state.last_success_at:
                since = state.last_success_at
        projects_jql = ", ".join(jql_quote(k) for k in project_keys)
        statuses_jql = ", ".join(f'"{s}"' for s in PAUSED_STATUSES)
        jql = f"project in ({projects_jql}) AND status WAS IN ({statuses_jql})"
        if since:
            jql += f' AND updated >= "{since.strftime("%Y-%m-%d %H:%M")}"'

        # История статусов приходит в том же поиске (expand=changelog) — без
        # отдельного запроса на каждую задачу; неполную историю дочитываем.
        seen = 0
        updated = 0
        async for jira_issue in self.jira.iter_issues(
            jql=jql,
            max_results=100,
            fields=["summary", "issuetype", "status", "project"],
            expand="changelog",
            # Статуса паузы может не быть в какой-то Jira — это не ошибка всего поиска.
            lenient=True,
        ):
            await self._check_cancelled()
            seen += 1
            issue = self.issue_repo.get_by_field("key", jira_issue.key)
            if not issue:
                continue
            await self._complete_changelog(jira_issue)
            if not is_complete(jira_issue.changelog):
                continue  # по обрывку истории дни паузы не пересчитываем
            days = paused_days_from_changes(status_changes(jira_issue.changelog))
            if issue.paused_days != days:
                issue.paused_days = days
                updated += 1
                if updated % 100 == 0:
                    self.db.commit()
        self._update_sync_state("paused_days", started_at)
        self.db.commit()
        logger.info(f"Paused days: {updated} of {seen} issues updated")
        return updated

    async def refresh_issues_by_keys(
        self,
        jira_keys: List[str],
        *,
        extra_field_ids: Optional[List[str]] = None,
        on_issue: Optional[Callable[[JiraIssueSchema, Issue], None]] = None,
        on_progress: Optional[Callable[[int, int, Optional[str]], Awaitable[None]]] = None,
    ) -> Tuple[int, int]:
        """Точечная синхронизация: перечитать с Jira только переданные ключи.

        Полезно, когда нужно дотащить новое поле (например,
        ``status_changed_at``) по уже существующему набору задач без
        полной пересинхронизации. Новые задачи НЕ создаются — если
        ключа нет локально, он молча пропускается.

        ``extra_field_ids`` — дополнительные кастомные поля, которые надо
        дотащить в этом же запросе (попадают в ``fields.._extra``), чтобы
        вызывающий мог обновить связанные данные без второго похода в Jira.

        ``on_issue(jira_issue, issue_row)`` — коллбек после upsert каждой
        задачи: вызывающий может обновить зависимые сущности (например,
        BacklogItem) в той же сессии, используя уже загруженный ``jira_issue``.

        ``on_progress(matched, total, current_key)`` — async-коллбек прогресса
        после каждой обработанной задачи (для SSE-стрима).

        Returns ``(matched, total_requested)``.
        """
        if not jira_keys:
            return 0, 0

        await self._ensure_auto_field_ids()
        await self._ensure_status_categories()
        product_field_id = self._get_setting("jira_team_field_id")
        participating_field_id = self._get_setting("jira_participating_teams_field_id")
        goals_field_id = self._get_setting("jira_goals_field_id")
        goal_field_id = self._get_setting("jira_goal_field_id")
        behavior_field_id = self._get_setting("jira_current_behavior_field_id")
        extra_fields = [
            fid for fid in (
                product_field_id, participating_field_id, goals_field_id,
                goal_field_id, behavior_field_id,
            ) if fid
        ]
        for fid in self._configured_planned_field_ids():
            if fid not in extra_fields:
                extra_fields.append(fid)
        for fid in (extra_field_ids or []):
            if fid and fid not in extra_fields:
                extra_fields.append(fid)
        planned_field_ids = self._resolve_planned_field_ids()
        base_fields = [
            "summary", "description", "issuetype", "status",
            "priority", "project", "parent", "creator", "reporter",
            "assignee", "created", "updated",
            "duedate", "resolution", "resolutiondate",
        ]
        fields = base_fields + list(extra_fields)

        BATCH = 100
        matched = 0
        total = len(jira_keys)
        logger.info(f"Refreshing {total} issues by key (batch={BATCH})")

        for i in range(0, total, BATCH):
            await self._check_cancelled()
            batch = jira_keys[i:i + BATCH]
            keys_jql = ", ".join(jql_quote(k) for k in batch)
            jql = f"key in ({keys_jql})"

            # lenient: ключ задачи, удалённой в Jira, — предупреждение, а не
            # ошибка всей пачки.
            async for jira_issue in self.jira.iter_issues(
                jql=jql,
                max_results=BATCH,
                fields=fields,
                expand="changelog",
                lenient=True,
            ):
                existing = self.issue_repo.get_by_field("jira_issue_id", jira_issue.id)
                if not existing:
                    continue

                project = self._get_project_by_jira_id(jira_issue.fields.project.id)
                if not project:
                    continue

                parent_id = None
                parent_key = _parent_key_of(jira_issue.fields, planned_field_ids)
                if parent_key:
                    parent = self.issue_repo.get_by_field("key", parent_key)
                    if parent:
                        parent_id = parent.id

                if jira_issue.fields.creator:
                    self._ensure_employee(jira_issue.fields.creator)

                extra_kwargs: dict[str, Any] = {}
                if extra_fields:
                    extra = jira_issue.fields._extra
                    if product_field_id:
                        prod = _extract_team_values(extra, product_field_id)
                        extra_kwargs["team"] = prod[0] if prod else None
                    if participating_field_id:
                        extra_kwargs["participating_teams"] = _extract_team_values(
                            extra, participating_field_id
                        )
                    if goals_field_id:
                        goals_list = _extract_team_values(extra, goals_field_id)
                        extra_kwargs["goals"] = ", ".join(goals_list) if goals_list else ""
                    if goal_field_id:
                        extra_kwargs["goal_text"] = _extract_text_field(extra, goal_field_id)
                    if behavior_field_id:
                        extra_kwargs["current_behavior"] = _extract_text_field(extra, behavior_field_id)

                await self._complete_changelog(jira_issue)
                issue_row, _ = self._upsert_issue(
                    jira_issue, project.id, parent_id,
                    planned_field_ids=planned_field_ids,
                    **extra_kwargs,
                )
                if on_issue is not None:
                    on_issue(jira_issue, issue_row)
                matched += 1
                if on_progress is not None:
                    self.db.commit()  # отправка прогресса уступает цикл другим
                    await on_progress(matched, total, jira_issue.key)

            self.db.commit()
            logger.debug(f"Refreshed {matched} issues so far ({i + len(batch)}/{total} keys processed)")

        logger.info(f"Refresh complete: {matched} of {total} updated")
        return matched, total

    async def sync_team_issues(self, teams: List[str]) -> dict:
        """Подтянуть новые/изменённые задачи выбранных команд за день.

        Для каждой команды строим JQL вида
        ``project in (scope) AND (cf[X]="team" OR cf[Y]="team")
        AND updated >= "<team-cursor>"`` и идём по страницам Jira.
        Курсор хранится в ``sync_state(entity_name="issues", scope=<team>)``
        и обновляется только на успех. Новые задачи создаются, изменённые —
        апдейтятся через штатный ``_upsert_issue``.

        Returns dict ``{team_name: {"matched": N, "created": M, "since": iso|null}}``.
        """
        if not teams:
            return {}

        await self._ensure_auto_field_ids()
        await self._ensure_status_categories()
        product_field_id = self._get_setting("jira_team_field_id")
        participating_field_id = self._get_setting("jira_participating_teams_field_id")
        goals_field_id = self._get_setting("jira_goals_field_id")
        goal_field_id = self._get_setting("jira_goal_field_id")
        behavior_field_id = self._get_setting("jira_current_behavior_field_id")
        extra_fields = [
            fid for fid in (
                product_field_id, participating_field_id, goals_field_id,
                goal_field_id, behavior_field_id,
            ) if fid
        ]
        for fid in self._configured_planned_field_ids():
            if fid not in extra_fields:
                extra_fields.append(fid)
        planned_field_ids = self._resolve_planned_field_ids()

        # Dedupe field ids when product/participating point to the same column
        # (common in this tenant — both = customfield_11526).
        team_field_ids: list[str] = []
        for fid in (product_field_id, participating_field_id):
            if fid and fid not in team_field_ids:
                team_field_ids.append(fid)
        if not team_field_ids:
            raise ValueError(
                "Не настроены поля команды в AppSetting "
                "('jira_team_field_id' / 'jira_participating_teams_field_id')"
            )

        scope_keys = self._get_scope_project_keys()
        if not scope_keys:
            raise ValueError("Scope проектов пуст — нечего синхронизировать")

        base_fields = [
            "summary", "description", "issuetype", "status",
            "priority", "project", "parent", "creator", "reporter",
            "assignee", "created", "updated",
            "duedate", "resolution", "resolutiondate",
        ]
        request_fields = base_fields + list(extra_fields)

        projects_jql = ", ".join(jql_quote(k) for k in scope_keys)

        report: dict = {}
        for team in teams:
            await self._check_cancelled()
            state = self._get_sync_state("issues", scope=team)
            since = state.last_success_at if state else None
            run_start = datetime.utcnow()

            cf_clauses = [self._team_jql_clause(fid, team) for fid in team_field_ids]
            team_clause = cf_clauses[0] if len(cf_clauses) == 1 else "(" + " OR ".join(cf_clauses) + ")"
            jql = f"project in ({projects_jql}) AND {team_clause}"
            if since:
                jql += f' AND updated >= "{since.strftime("%Y-%m-%d %H:%M")}"'
            jql += " ORDER BY key ASC"

            logger.info(f"Team sync [{team}]: JQL={jql!r}")
            matched = 0
            created = 0
            try:
                async for jira_issue in self.jira.iter_issues(
                    jql=jql,
                    max_results=100,
                    fields=request_fields,
                    expand="changelog",
                ):
                    await self._check_cancelled()
                    project = self._get_project_by_jira_id(jira_issue.fields.project.id)
                    if not project:
                        continue

                    parent_id = None
                    parent_key = _parent_key_of(jira_issue.fields, planned_field_ids)
                    if parent_key:
                        parent = self.issue_repo.get_by_field("key", parent_key)
                        if parent:
                            parent_id = parent.id

                    if jira_issue.fields.creator:
                        self._ensure_employee(jira_issue.fields.creator)

                    extra_kwargs: dict[str, Any] = {}
                    extra = jira_issue.fields._extra
                    if product_field_id:
                        prod = _extract_team_values(extra, product_field_id)
                        extra_kwargs["team"] = prod[0] if prod else None
                    if participating_field_id:
                        extra_kwargs["participating_teams"] = _extract_team_values(
                            extra, participating_field_id
                        )
                    if goals_field_id:
                        goals_list = _extract_team_values(extra, goals_field_id)
                        extra_kwargs["goals"] = ", ".join(goals_list) if goals_list else ""
                    if goal_field_id:
                        extra_kwargs["goal_text"] = _extract_text_field(extra, goal_field_id)
                    if behavior_field_id:
                        extra_kwargs["current_behavior"] = _extract_text_field(extra, behavior_field_id)

                    await self._complete_changelog(jira_issue)
                    _, was_created = self._upsert_issue(
                        jira_issue, project.id, parent_id,
                        planned_field_ids=planned_field_ids,
                        **extra_kwargs,
                    )
                    matched += 1
                    if was_created:
                        created += 1

                    if matched % 50 == 0:
                        self.db.commit()
                # Successful run — move cursor forward. Buffer by 1 minute to
                # cover any issue whose `updated` lands in the same minute as
                # run_start (Jira JQL compares at minute granularity).
                buffered = run_start.replace(second=0, microsecond=0)
                # subtract 60s
                from datetime import timedelta
                cursor = buffered - timedelta(minutes=1)
                self._update_sync_state(
                    "issues", cursor, scope=team, error=None,
                )
                self.db.commit()
                report[team] = {
                    "matched": matched,
                    "created": created,
                    "since": since.isoformat() if since else None,
                }
            except Exception as exc:  # keep running for other teams
                logger.exception(f"Team sync [{team}] failed")
                self.db.rollback()
                # Record the error on the team's cursor row (don't move it).
                prev_since = state.last_success_at if state else None
                self._update_sync_state(
                    "issues",
                    prev_since or datetime.utcfromtimestamp(0),
                    scope=team,
                    error=str(exc)[:2000],
                )
                self.db.commit()
                report[team] = {"matched": matched, "created": created, "error": str(exc)}

        return report

    @staticmethod
    def _team_jql_clause(field_id: str, team_value: str) -> str:
        """Build a JQL equality clause for a Jira custom team field.

        ``field_id`` is the AppSetting value (e.g. ``"customfield_11526"``);
        Jira JQL expects ``cf[11526]`` numeric notation. Falls back to the
        raw id in quotes if parsing fails — works for named fields.
        """
        numeric = field_id.split("_")[-1]
        if numeric.isdigit():
            return f"cf[{numeric}] = {jql_quote(team_value)}"
        return f'"{field_id}" = {jql_quote(team_value)}'

    # === Worklog sync ===
    
    def _get_employee_by_jira_id(self, jira_account_id: str) -> Optional[Employee]:
        """Get local employee by Jira account ID."""
        return self.employee_repo.get_by_field("jira_account_id", jira_account_id)
    
    def _upsert_worklog(
        self,
        jira_worklog: JiraWorklogSchema,
        issue_id: str,
        employee_id: str,
    ) -> Tuple[Worklog, bool]:
        """Upsert worklog from Jira."""
        return self.worklog_repo.upsert_by_field(
            "jira_worklog_id",
            jira_worklog.id,
            _worklog_data(jira_worklog, issue_id, employee_id),
        )

    def _known_worklogs(
        self, worklogs: list[JiraWorklogSchema],
    ) -> list[Tuple[JiraWorklogSchema, str, str]]:
        """Ворклоги задач из базы как ``(ворклог, id задачи в базе, ключ задачи)``.

        Задачи ищутся по id в Jira порциями по ``IN_CHUNK`` — только колонки,
        без объектов. Ворклоги задач, которых нет в базе, отбрасываются:
        охват не расширяем.
        """
        refs: dict[str, Tuple[str, str]] = {}
        for ids in _in_chunks({wl.issueId for wl in worklogs}):
            for jira_id, issue_id, key in self.db.query(
                Issue.jira_issue_id, Issue.id, Issue.key
            ).filter(Issue.jira_issue_id.in_(ids)):
                refs[jira_id] = (issue_id, key)
        return [
            (wl, *refs[wl.issueId]) for wl in worklogs if wl.issueId in refs
        ]

    async def _known_worklog_chunks(
        self, since_dt: datetime,
    ) -> AsyncIterator[list[Tuple[JiraWorklogSchema, str, str]]]:
        """Ворклоги, изменённые с ``since_dt``, пачками по ``WORKLOG_CHUNK``.

        Поток из Jira не копится в памяти: каждые ``WORKLOG_CHUNK`` ворклогов
        сверяются с базой (:meth:`_known_worklogs`) и отдаются вызывающему.
        """
        raw: list[JiraWorklogSchema] = []
        async for wl in self.jira.get_worklogs_updated_since(since_dt):
            await self._check_cancelled()
            raw.append(wl)
            if len(raw) >= WORKLOG_CHUNK:
                known = self._known_worklogs(raw)
                raw = []
                if known:
                    yield known
        known = self._known_worklogs(raw)
        if known:
            yield known

    def _upsert_worklog_chunk(
        self,
        chunk: list[Tuple[JiraWorklogSchema, str]],
        employee_cache: dict[str, Employee],
    ) -> int:
        """Записать пачку ``(ворклог, id задачи в базе)``; вернуть число новых.

        Авторы — через кэш сотрудников, уже записанные ворклоги — одним запросом
        на каждые ``IN_CHUNK`` id вместо запроса на каждый ворклог.
        """
        employee_ids = [
            self._ensure_employee_cached(_author_as_user(wl.author), employee_cache).id
            for wl, _ in chunk
        ]
        existing: dict[str, Worklog] = {}
        for ids in _in_chunks({wl.id for wl, _ in chunk}):
            for found in self.db.query(Worklog).filter(Worklog.jira_worklog_id.in_(ids)):
                existing[found.jira_worklog_id] = found
        created = 0
        for (wl, issue_id), employee_id in zip(chunk, employee_ids):
            data = _worklog_data(wl, issue_id, employee_id)
            row = existing.get(wl.id)
            if row is None:
                row = Worklog(**data)
                self.db.add(row)
                existing[wl.id] = row
                created += 1
            else:
                for field, value in data.items():
                    setattr(row, field, value)
        self.db.flush()
        return created

    async def sync_worklogs(
        self,
        issue_keys: Optional[List[str]] = None,
        limit_issues: Optional[int] = None,
    ) -> int:
        """Sync worklogs for issues.

        Args:
            issue_keys: Specific issue keys to sync worklogs for.
                       If None, syncs worklogs for all locally synced issues.
            limit_issues: Опционально — верхний предел числа задач. Если не
                задан, обходим весь бэклог задач (без тихого ограничения).
        """
        logger.info("Starting worklogs sync...")

        # Get issues to sync worklogs for
        if issue_keys:
            issues = [
                self.issue_repo.get_by_field("key", key)
                for key in issue_keys
            ]
            issues = [i for i in issues if i]
        else:
            query = self.db.query(Issue)
            if limit_issues is not None:
                query = query.limit(limit_issues)
            issues = query.all()
        
        logger.info(f"Syncing worklogs for {len(issues)} issues...")
        
        count = 0
        for idx, issue in enumerate(issues):
            await self._check_cancelled()
            try:
                async for jira_worklog in self.jira.iter_worklogs_for_issue(
                    issue_id=issue.jira_issue_id
                ):
                    # Ensure author exists as employee
                    employee = self._ensure_employee(_author_as_user(jira_worklog.author))

                    # Upsert worklog
                    worklog, created = self._upsert_worklog(
                        jira_worklog,
                        issue.id,
                        employee.id,
                    )
                    if created:
                        self.stats.worklogs_created += 1
                    self.stats.worklogs_synced += 1
                    count += 1
                
            except Exception as e:
                error_msg = f"Error syncing worklogs for {issue.key}: {e}"
                logger.error(error_msg)
                self.stats.errors.append(error_msg)
            
            if (idx + 1) % 20 == 0:
                logger.debug(f"Processed worklogs for {idx + 1}/{len(issues)} issues...")
                self.db.commit()
        
        self._update_sync_state("worklogs", datetime.utcnow())
        self.db.commit()
        
        logger.info(f"Worklogs sync complete: {count} synced, {self.stats.worklogs_created} created")
        return count
    
    # === Comment sync ===

    def _upsert_comment(
        self,
        jira_comment: JiraCommentSchema,
        issue_id: str,
        author_id: Optional[str] = None,
    ) -> Tuple[Comment, bool]:
        """Upsert comment from Jira."""
        data = {
            "jira_comment_id": jira_comment.id,
            "body": jira_comment.body_text,
            "jira_created_at": _drop_tz(jira_comment.created_datetime),
            "issue_id": issue_id,
            "author_id": author_id,
            "synced_at": datetime.utcnow(),
        }
        return self.comment_repo.upsert_by_field(
            "jira_comment_id",
            jira_comment.id,
            data,
        )

    async def sync_comments(
        self,
        issue_keys: Optional[List[str]] = None,
        limit_issues: Optional[int] = None,
    ) -> int:
        """Синхронизация комментариев к задачам.

        Args:
            issue_keys: Конкретные ключи задач. Если None — все локальные задачи.
            limit_issues: Опциональный верхний предел числа задач. Без значения
                обходим все локальные задачи (без тихого ограничения).
        """
        logger.info("Starting comments sync...")

        if issue_keys:
            issues = [
                self.issue_repo.get_by_field("key", key)
                for key in issue_keys
            ]
            issues = [i for i in issues if i]
        else:
            query = self.db.query(Issue)
            if limit_issues is not None:
                query = query.limit(limit_issues)
            issues = query.all()

        logger.info(f"Syncing comments for {len(issues)} issues...")

        count = 0
        for idx, issue in enumerate(issues):
            await self._check_cancelled()
            try:
                async for jira_comment in self.jira.iter_comments_for_issue(
                    issue_id=issue.jira_issue_id
                ):
                    # Ensure author exists as employee (анонимный — без автора)
                    author_id = (
                        self._ensure_employee(_author_as_user(jira_comment.author)).id
                        if jira_comment.author is not None
                        else None
                    )

                    comment, created = self._upsert_comment(
                        jira_comment,
                        issue.id,
                        author_id,
                    )
                    if created:
                        self.stats.comments_created += 1
                    self.stats.comments_synced += 1
                    count += 1

            except Exception as e:
                error_msg = f"Error syncing comments for {issue.key}: {e}"
                logger.error(error_msg)
                self.stats.errors.append(error_msg)

            if (idx + 1) % 20 == 0:
                logger.debug(f"Processed comments for {idx + 1}/{len(issues)} issues...")
                self.db.commit()

        self._update_sync_state("comments", datetime.utcnow())
        self.db.commit()

        logger.info(f"Comments sync complete: {count} synced, {self.stats.comments_created} created")
        return count

    # === Full sync ===
    
    async def full_sync(
        self,
        project_keys: Optional[List[str]] = None,
        incremental: bool = True,
    ) -> SyncStats:
        """Полная синхронизация в правильном порядке.

        Порядок: Projects -> Issues -> Worklogs -> Comments
        (Employees создаются автоматически при встрече)
        Фильтрация по scope_projects, если project_keys не передан.
        """
        logger.info("Starting full sync...")
        self.stats = SyncStats()

        try:
            # 1. Sync projects (filtered by scope)
            await self.sync_projects()

            # 2. Sync issues (filtered by scope)
            await self.sync_issues(
                project_keys=project_keys,
                incremental=incremental,
            )

            # 3. Sync worklogs
            await self.sync_worklogs()

            # 4. Sync comments
            await self.sync_comments()

        except Exception as e:
            error_msg = f"Full sync failed: {e}"
            logger.error(error_msg)
            self.stats.errors.append(error_msg)
            raise
        finally:
            self.stats.finish()

        logger.info(f"Full sync complete in {self.stats.duration_seconds:.1f}s")
        return self.stats

    async def reload_worklogs_since(
        self,
        since: date,
        on_progress: Optional[
            Callable[["ReloadStats", Optional[str]], Awaitable[None]]
        ] = None,
    ) -> ReloadStats:
        """Удаляет worklog'и с ``started_at >= since`` и перечитывает их
        из Jira по JQL ``worklogDate >= since``.

        .. deprecated::
            Используйте :meth:`reload_worklogs_v2_bulk` — он использует
            bulk Jira API (/worklog/updated → /worklog/list) и работает в
            50–100× быстрее. Этот метод сохранён для обратной совместимости.

        Перебирает только те issue, что уже есть в локальной БД: незнакомые
        пропускаются, чтобы не расширять scope молча. Не трогает
        ``sync_state.last_sync``.

        ``on_progress`` — опциональный async-коллбек, вызывается после коммита
        каждого обработанного issue: ``(stats, current_jira_key)``. Используется
        SSE-эндпоинтом для стрима прогресса; для пропущенных (незнакомых) issue
        не вызывается.
        """
        since_dt = datetime.combine(since, datetime.min.time())
        deleted = (
            self.db.query(Worklog)
            .filter(Worklog.started_at >= since_dt, _not_cloud_worklog())
            .delete(synchronize_session=False)
        )
        self.db.commit()

        stats = ReloadStats(deleted=deleted)
        if on_progress is not None:
            await on_progress(stats, None)
        jql = f'worklogDate >= "{since.isoformat()}"'

        async for jira_issue in self.jira.iter_issues(
            jql,
            fields=["summary", "issuetype", "status", "project"],
            max_results=100,
        ):
            await self._check_cancelled()
            local = (
                self.db.query(Issue)
                .filter(Issue.jira_issue_id == jira_issue.id)
                .one_or_none()
            )
            if local is None:
                continue
            stats.issues_scanned += 1
            async for wl in self.jira.iter_worklogs_for_issue(jira_issue.id):
                if _drop_tz(wl.started_datetime) < since_dt:
                    continue
                employee = self._ensure_employee(_author_as_user(wl.author))
                _, created = self._upsert_worklog(wl, local.id, employee.id)
                if created:
                    stats.worklogs_inserted += 1
            self.db.commit()
            if on_progress is not None:
                await on_progress(stats, jira_issue.key)

        return stats

    async def reload_worklogs_v2_bulk(
        self,
        since: date,
        on_progress: Optional[
            Callable[["ReloadStats", Optional[str]], Awaitable[None]]
        ] = None,
    ) -> ReloadStats:
        """Жёсткая перезагрузка worklog'ов через bulk Jira API.

        В 50–100× быстрее, чем :meth:`reload_worklogs_since`, потому что
        использует /worklog/updated → /worklog/list вместо per-issue JQL +
        iter_worklogs_for_issue.

        Алгоритм:
        1. DELETE worklogs WHERE started_at >= since_dt. Commit сразу.
        2. Emit progress с количеством удалённых строк.
        3. get_worklogs_updated_since(since_dt) читается потоком (what is
           updated >= started, всегда верно) пачками по ``WORKLOG_CHUNK``;
           задачи пачки ищутся в базе, ворклоги задач вне базы отбрасываются.
        4. В пачке пропускаем started_datetime < since_dt (исторический дрейф),
           пишем остальное, commit и on_progress после каждой пачки.
        """
        since_dt = datetime.combine(since, datetime.min.time())

        # Шаг 1: удалить старые строки (облачные — нет: из Jira они не вернутся)
        deleted = (
            self.db.query(Worklog)
            .filter(Worklog.started_at >= since_dt, _not_cloud_worklog())
            .delete(synchronize_session=False)
        )
        self.db.commit()

        stats = ReloadStats(deleted=deleted)

        # Шаг 2: прогресс — удаление завершено
        if on_progress is not None:
            await on_progress(stats, None)

        employee_cache: dict[str, Employee] = {
            e.jira_account_id: e for e in self.db.query(Employee).all()
        }
        scanned: set[str] = set()
        async for chunk in self._known_worklog_chunks(since_dt):
            fresh: list[Tuple[JiraWorklogSchema, str]] = []
            for wl, issue_id, _key in chunk:
                scanned.add(issue_id)
                # Фильтрация исторического дрейфа
                if _drop_tz(wl.started_datetime) < since_dt:
                    continue
                fresh.append((wl, issue_id))
            stats.issues_scanned = len(scanned)
            stats.worklogs_inserted += self._upsert_worklog_chunk(fresh, employee_cache)
            # Старые строки уже удалены и закоммичены — каждая записанная пачка
            # сразу сохраняется, обрыв посередине не оставит период пустым.
            self.db.commit()
            if on_progress is not None:
                await on_progress(stats, chunk[-1][2])

        return stats

    async def update_worklogs_since(
        self,
        since: date,
        teams: Optional[List[str]] = None,
        on_progress: Optional[
            Callable[["UpdateStats", Optional[str]], Awaitable[None]]
        ] = None,
    ) -> "UpdateStats":
        """Мягкое обновление ворклогов: upsert + per-issue delete diff.

        - **Ведро A** (всегда): JQL ``updated >= since``. Для каждого issue,
          уже существующего локально, перечитываются все ворклоги из Jira и
          upsert'ятся. Ворклоги, отсутствующие в Jira, удаляются из локальной БД.
          Незнакомые issue пропускаются.
        - **Ведро B** (если ``teams`` задан): JQL
          ``worklogAuthor = <логин> AND updated >= since`` по каждому сотруднику
          из ``employee_teams.team IN teams``. Незнакомые issue создаются
          с ``out_of_scope=True``. Аналогичный delete diff применяется ко всем
          ворклогам задачи (не только от текущего автора).

        Не трогает ``sync_state``. Прогресс — через
        ``on_progress(stats, current_key)``.
        """
        stats = UpdateStats()
        since_iso = since.isoformat()

        # ─── Ведро A ───
        jql_a = f'updated >= "{since_iso}"'
        async for jira_issue in self.jira.iter_issues(
            jql_a,
            fields=["summary", "issuetype", "status", "project"],
            max_results=100,
        ):
            await self._check_cancelled()
            local = (
                self.db.query(Issue)
                .filter(Issue.jira_issue_id == jira_issue.id)
                .one_or_none()
            )
            if local is None:
                continue
            stats.bucket_a_issues_scanned += 1
            jira_wl_ids: set[str] = set()
            async for wl in self.jira.iter_worklogs_for_issue(jira_issue.id):
                await self._check_cancelled()
                jira_wl_ids.add(wl.id)
                employee = self._ensure_employee(_author_as_user(wl.author))
                self._upsert_worklog(wl, local.id, employee.id)
                stats.bucket_a_worklogs_upserted += 1
            # Delete diff: удаляем ворклоги, которых уже нет в Jira
            if jira_wl_ids:
                local_wl_ids: set[str] = {
                    row[0]
                    for row in self.db.query(Worklog.jira_worklog_id).filter(
                        Worklog.issue_id == local.id
                    ).all()
                }
                stale_ids = local_wl_ids - jira_wl_ids
                if stale_ids:
                    deleted_count = (
                        self.db.query(Worklog)
                        .filter(
                            Worklog.issue_id == local.id,
                            Worklog.jira_worklog_id.in_(stale_ids),
                            _not_cloud_worklog(),
                        )
                        .delete(synchronize_session=False)
                    )
                    stats.bucket_a_worklogs_deleted += deleted_count
            stats.touched_issue_keys.add(jira_issue.key)
            self.db.commit()
            if on_progress is not None:
                await on_progress(stats, jira_issue.key)

        # ─── Ведро B ───
        if teams:
            await self._update_worklogs_bucket_b(
                since_iso, teams, stats, on_progress,
            )

        return stats

    async def update_worklogs_v2(
        self,
        since: date,
        teams: Optional[List[str]] = None,
        started_from: Optional[date] = None,
        on_progress: Optional[
            Callable[["UpdateStats", Optional[str]], Awaitable[None]]
        ] = None,
    ) -> "UpdateStats":
        """Worklog sync через bulk API (worklog/updated → worklog/list).

        Вместо Bucket A per-issue, использует:
        1. GET /worklog/updated — все изменённые worklog ID за период
        2. POST /worklog/list — батч-загрузка содержимого, читается потоком
        3. Upsert пачками по ``WORKLOG_CHUNK`` только для issue которые есть
           в локальной БД; commit после каждой пачки
        4. Удаление ворклогов, удалённых в Jira, через GET /worklog/deleted
           (ловит ВСЕ удалённые ворклоги, не только по touched issues)
        5. Bucket B (если teams задан) — остаётся как есть.

        Курсор ворклогов двигает вызывающий и только после успеха всего
        прохода; повтор после обрыва перезапишет уже сохранённые пачки.
        ``started_from`` — ворклоги с более ранней датой списания пропускаются.
        """
        stats = UpdateStats()
        since_dt = datetime.combine(since, datetime.min.time())
        started_from_dt = datetime.combine(started_from, datetime.min.time()) if started_from else None

        # Employee cache — типично 30-50 уникальных авторов на 41k ворклогов.
        employee_cache: dict[str, Employee] = {
            e.jira_account_id: e for e in self.db.query(Employee).all()
        }

        # Шаг 1-3: каждая пачка сохраняется сразу — без одной долгой транзакции
        # на весь поток, которая держала бы запись в базу для остальных.
        async for chunk in self._known_worklog_chunks(since_dt):
            if started_from_dt is not None:
                chunk = [c for c in chunk if (_drop_tz(c[0].started_datetime) or started_from_dt) >= started_from_dt]
                if not chunk:
                    continue
            self._upsert_worklog_chunk(
                [(wl, issue_id) for wl, issue_id, _key in chunk], employee_cache,
            )
            self.db.commit()
            stats.bucket_a_worklogs_upserted += len(chunk)
            stats.touched_issue_keys.update(key for _wl, _id, key in chunk)

        # Шаг 4: удалить ворклоги удалённые в Jira с момента since.
        # Собираем все ID и удаляем порциями вместо N SELECT+DELETE.
        deleted_ids: set[str] = set()
        async for wl_id in self.jira.iter_deleted_worklog_ids(since_dt):
            await self._check_cancelled()
            deleted_ids.add(str(wl_id))
        for ids in _in_chunks(deleted_ids):
            removed = (
                self.db.query(Worklog)
                .filter(Worklog.jira_worklog_id.in_(ids))
                .delete(synchronize_session=False)
            )
            stats.bucket_a_worklogs_deleted += removed

        self.db.commit()

        # ─── Ведро B ───
        if teams:
            await self._update_worklogs_bucket_b(
                since.isoformat(), teams, stats, on_progress,
            )

        return stats

    async def _update_worklogs_bucket_b(
        self,
        since_iso: str,
        teams: List[str],
        stats: "UpdateStats",
        on_progress: Optional[
            Callable[["UpdateStats", Optional[str]], Awaitable[None]]
        ] = None,
    ) -> None:
        """Employee-centric проход. Для каждого сотрудника из указанных
        команд — JQL по ``worklogAuthor``. Незнакомые issue создаём
        с ``out_of_scope=True``; их ворклоги от ЛЮБОГО автора (не только
        наших) попадают в БД, чтобы не разделять граф."""
        from app.services import team_membership as tm

        # Собрать всех, кто КОГДА-ЛИБО состоял в этих командах: у выбывшего
        # история ворклогов должна догружаться, иначе прошлые кварталы
        # «сдуваются» задним числом.
        emp_ids = tm.members_ever(self.db, list(teams))
        emps = (
            self.db.query(Employee)
            .filter(Employee.id.in_(list(emp_ids)))
            .distinct()
            .all()
            if emp_ids
            else []
        )
        # Dedup: одна задача может встретиться у нескольких сотрудников команды.
        # Delete diff применяем только при первом обходе задачи.
        seen_issues: set[str] = set()
        skipped_no_login = 0
        for emp in emps:
            await self._check_cancelled()
            if not emp.jira_username:
                # Без логина Jira DC искать списания нечем: сотрудник не привязан
                # к новой Jira (после переезда — id с префиксом «cloud:»).
                skipped_no_login += 1
                continue
            jql = f'worklogAuthor = {jql_quote(emp.jira_username)} AND updated >= "{since_iso}"'
            # lenient: логин уволенного или переименованного сотрудника —
            # предупреждение в журнал, а не остановка обновления для всех.
            async for jira_issue in self.jira.iter_issues(
                jql,
                fields=["summary", "issuetype", "status", "project"],
                max_results=100,
                lenient=True,
            ):
                await self._check_cancelled()
                local = (
                    self.db.query(Issue)
                    .filter(Issue.jira_issue_id == jira_issue.id)
                    .one_or_none()
                )
                if local is None:
                    local = self._create_out_of_scope_issue(jira_issue)
                    stats.bucket_b_out_of_scope_created += 1
                stats.bucket_b_issues_scanned += 1
                jira_wl_ids_b: set[str] = set()
                async for wl in self.jira.iter_worklogs_for_issue(jira_issue.id):
                    await self._check_cancelled()
                    jira_wl_ids_b.add(wl.id)
                    employee = self._ensure_employee(_author_as_user(wl.author))
                    self._upsert_worklog(wl, local.id, employee.id)
                    stats.bucket_b_worklogs_upserted += 1
                # Delete diff — только при первом обходе задачи
                if jira_wl_ids_b and jira_issue.id not in seen_issues:
                    local_wl_ids_b: set[str] = {
                        row[0]
                        for row in self.db.query(Worklog.jira_worklog_id).filter(
                            Worklog.issue_id == local.id
                        ).all()
                    }
                    stale_ids_b = local_wl_ids_b - jira_wl_ids_b
                    if stale_ids_b:
                        deleted_b = (
                            self.db.query(Worklog)
                            .filter(
                                Worklog.issue_id == local.id,
                                Worklog.jira_worklog_id.in_(stale_ids_b),
                                _not_cloud_worklog(),
                            )
                            .delete(synchronize_session=False)
                        )
                        stats.bucket_b_worklogs_deleted += deleted_b
                seen_issues.add(jira_issue.id)
                stats.touched_issue_keys.add(jira_issue.key)
                self.db.commit()
                if on_progress is not None:
                    await on_progress(stats, jira_issue.key)
        if skipped_no_login:
            logger.info(
                "Bucket B: пропущено сотрудников без логина Jira — %d", skipped_no_login,
            )

    def _create_out_of_scope_issue(self, jira_issue) -> "Issue":
        """Создать Issue с ``out_of_scope=True`` + автосоздать Project
        если его нет. Минимальный набор полей — summary/type/status/project."""
        proj_payload = jira_issue.fields.project
        project = (
            self.db.query(Project)
            .filter(Project.jira_project_id == proj_payload.id)
            .one_or_none()
        )
        if project is None:
            project = Project(
                jira_project_id=proj_payload.id,
                key=proj_payload.key,
                name=proj_payload.name,
                synced_at=datetime.utcnow(),
            )
            self.db.add(project)
            self.db.flush()

        status_obj = jira_issue.fields.status
        status_cat = None
        cat_obj = getattr(status_obj, "statusCategory", None)
        if cat_obj is not None:
            status_cat = getattr(cat_obj, "key", None)

        issue = Issue(
            jira_issue_id=jira_issue.id,
            key=jira_issue.key,
            project_id=project.id,
            summary=jira_issue.fields.summary,
            issue_type=jira_issue.fields.issuetype.name,
            status=status_obj.name,
            status_category=status_cat,
            out_of_scope=True,
            synced_at=datetime.utcnow(),
        )
        self.db.add(issue)
        self.db.flush()
        return issue
