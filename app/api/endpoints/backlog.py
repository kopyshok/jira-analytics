"""Backlog items API endpoints.

Карточки проектов не зависят от периода. Приоритет и участники относятся к кварталу команды.
"""

import asyncio
import json
from contextlib import suppress
from datetime import datetime
from typing import Annotated, Awaitable, Callable, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, joinedload

from app.connectors.jira_client import JiraClient, JiraClientError
from app.core.auth_deps import get_current_user
from app.database import get_db
from app.core.loop_guard import db_on_loop_allowed
from app.models import AppSetting, BacklogItem, Employee, Issue, PlanningScenario, ScenarioAllocation
from app.repositories.base import BaseRepository
from app.schemas.multi_team_progress import MultiTeamProgressOut
from app.services import subgroup_filter as sgf
from app.services.subgroup_resolver import SubgroupResolver
from app.services.subgroup_filter import parse_subgroups_csv
from app.services.backlog_service import (
    BACKLOG_CATEGORY,
    CANCEL_STATUSES,
    TRACKED_CATEGORIES,
    BacklogService,
    apply_jira_assignee,
    is_cancel_like,
    issue_is_multi_team,
    initiative_filter,
    stage_parent,
    mode_excluded_backlog_ids,
    mode_group_ids,
    multi_team_lock_enabled,
    parse_participating_teams,
)
from app.models.project_stage import ProjectStage, TeamProjectPlanning
from app.services.planning_candidates import (
    active_items, begin_plan_change, completed_for_archive, project_available, team_choices, uncheck_projects,
)
from app.services.plan_common import approved_period
from app.services.project_people import (
    approved_projects, apply_people, jira_source, people_for, project_for_edit, set_project_person,
    team_sources, validate_people,
)
from app.services.project_stages import _eligible, _participates
from app.services.project_groups import project_groups
from app.services.stage_rules import resolved
from app.services.category_resolver import CategoryResolver
from app.services.event_bus import EventBroadcaster, get_event_bus
from app.services.project_stages import EPICS, StageEdit, save_stage, stage_index, project_priorities, _initiative
from app.services.hierarchy_rules import is_explicit_leaf, is_service_epic, load_rules
from app.services.minor_changes import minor_changes_summary
from app.services.multi_team_progress import RfaProgress, multi_team_progress, row_progress
from app.utils.period import current_quarter
from app.services.plan_edit_service import PlanEditService, ROLES as PLAN_ROLES
from app.services.plan_sources import ROLE_SETTING_KEYS, disputes_for
from app.services.sync_service import SyncService
from app.services.jira_migration.state import ensure_sync_allowed


router = APIRouter()


# === Schemas ===

class BacklogItemCreate(BaseModel):
    title: str
    project_id: Optional[str] = None
    team: Optional[str] = None
    priority: Optional[int] = None
    estimate_analyst_hours: Optional[float] = Field(default=None, ge=0)
    estimate_dev_hours: Optional[float] = Field(default=None, ge=0)
    estimate_qa_hours: Optional[float] = Field(default=None, ge=0)
    estimate_opo_hours: Optional[float] = Field(default=None, ge=0)
    opo_analyst_ratio: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    impact: Optional[str] = None
    risk: Optional[str] = None
    parallel_count_analyst: Optional[int] = Field(default=None, ge=1, le=5)
    parallel_count_dev: Optional[int] = Field(default=None, ge=1, le=5)
    parallel_count_qa: Optional[int] = Field(default=None, ge=1, le=5)


class BacklogItemUpdate(BaseModel):
    title: Optional[str] = None
    project_id: Optional[str] = None
    team: Optional[str] = None
    priority: Optional[int] = Field(default=None, ge=1, le=10)
    estimate_analyst_hours: Optional[float] = Field(default=None, ge=0)
    estimate_dev_hours: Optional[float] = Field(default=None, ge=0)
    estimate_qa_hours: Optional[float] = Field(default=None, ge=0)
    estimate_opo_hours: Optional[float] = Field(default=None, ge=0)
    opo_analyst_ratio: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    impact: Optional[str] = None
    risk: Optional[str] = None
    parallel_count_analyst: Optional[int] = Field(default=None, ge=1, le=5)
    parallel_count_dev: Optional[int] = Field(default=None, ge=1, le=5)
    parallel_count_qa: Optional[int] = Field(default=None, ge=1, le=5)
    duration_analyst_days: Optional[float] = Field(default=None, ge=0)
    duration_dev_days: Optional[float] = Field(default=None, ge=0)
    duration_qa_days: Optional[float] = Field(default=None, ge=0)
    duration_launch_days: Optional[float] = Field(default=None, ge=0)
    customer: Optional[str] = Field(default=None, max_length=500)
    assignee_employee_id: Optional[str] = None
    developer_employee_id: Optional[str] = None


class ScenarioRef(BaseModel):
    id: str
    name: str


class EstimateCandidateSchema(BaseModel):
    """Значение роли из одного поля Jira (или сумма слагаемых) — для выбора при споре."""

    source: str
    label: str
    value: float


# Что значит переключатель «В план» у строки. Считается по всему бэклогу —
# от фильтра и вкладки списка не зависит:
# - regular — решает, идёт ли задача в сценарии;
# - inert — обычный эпик RFA «целиком»: его часы уже в ней, переключатель
#   ничего не меняет;
# - by_epics — RFA «по эпикам»: переключатель только про саму RFA;
# - by_epics_locked — RFA нескольких команд с эпиками: саму не включить.
InPlanRole = Literal["regular", "inert", "by_epics", "by_epics_locked"]


class StagePeople(BaseModel):
    assignee_employee_id: Optional[str] = None
    assignee_display_name: Optional[str] = None
    developer_employee_id: Optional[str] = None
    developer_display_name: Optional[str] = None
    customer: Optional[str] = None
    people_source_key: Optional[str] = None


class BacklogChildSchema(StagePeople):
    stage_kind: Optional[str] = None
    priority: Optional[int] = None
    team: Optional[str] = None
    id: str              # backlog_item.id (нужен для PATCH /included)
    issue_id: str
    key: str
    title: str
    issue_type: Optional[str] = None
    status: Optional[str] = None
    included_in_planning: bool = True
    # Включить «В план» нельзя — то же правило, что у строки-корня.
    include_locked: bool = False
    in_plan_role: InPlanRole = "regular"
    # Служебный эпик (Дискавери внутри RFA): часы сверх родителя, в план — по галочке.
    is_service_epic: bool = False
    # Плановые часы дочернего Эпика — чтобы строка-ребёнок в таблице показывала
    # свои АН/ПР/ТС/ОПЭ, а не нули.
    estimate_hours: Optional[float] = None
    estimate_analyst_hours: Optional[float] = None
    estimate_dev_hours: Optional[float] = None
    estimate_qa_hours: Optional[float] = None
    estimate_opo_hours: Optional[float] = None
    # Группа внутри команды: явная и разрешённая по лесенке.
    assigned_subgroup_id: Optional[str] = None
    subgroup_id: Optional[str] = None
    subgroup_source: Optional[str] = None
    # Спорные оценки: роли, где поля Jira дают разные значения и выбор не сделан,
    # и кандидаты для выбора по каждой такой роли.
    disputed_roles: List[str] = []
    estimate_candidates: dict[str, List[EstimateCandidateSchema]] = {}
    # Эпик мультикомандной RFA: сколько команд RFA уже взяли работу.
    multi_team_progress: Optional[MultiTeamProgressOut] = None


class ParentContextSchema(StagePeople):
    """Родительская задача, которой нет в текущем списке — только для контекста."""

    key: str
    title: str
    project_included: Optional[bool] = None
    subgroup_id: Optional[str] = None
    subgroup_ids: list[str] | None = None
    team: Optional[str] = None
    is_multi_team: bool = False


    project_priorities: Optional[dict[str, Optional[int]]] = None


class BacklogItemResponse(BaseModel):
    subgroup_ids: list[str] | None = None
    subgroup_hours: dict[str, dict[str, float]] = Field(default_factory=dict)
    project_included: Optional[bool] = None
    people_source_key: Optional[str] = None
    current_people: Optional[StagePeople] = None
    project_priorities: Optional[dict[str, Optional[int]]] = None
    id: str
    title: str
    project_id: Optional[str] = None
    team: Optional[str] = None
    issue_id: Optional[str] = None
    jira_key: Optional[str] = None
    priority: Optional[int] = None
    estimate_hours: Optional[float] = None  # derived sum
    estimate_analyst_hours: Optional[float] = None
    estimate_dev_hours: Optional[float] = None
    estimate_qa_hours: Optional[float] = None
    estimate_opo_hours: Optional[float] = None
    opo_analyst_ratio: Optional[float] = None
    impact: Optional[str] = None
    risk: Optional[str] = None
    archived_at: Optional[datetime] = None
    in_work: bool = False
    approved_scenarios: List[ScenarioRef] = []
    assignee_employee_id: Optional[str] = None
    assignee_display_name: Optional[str] = None
    developer_employee_id: Optional[str] = None
    developer_display_name: Optional[str] = None
    customer: Optional[str] = None
    cost_type: Optional[str] = None
    # Denormalized Jira status of the linked issue (null for manual items).
    jira_status: Optional[str] = None
    jira_status_category: Optional[str] = None
    jira_status_changed_at: Optional[datetime] = None
    # True если задача сидит в архиве из-за своего статуса в Jira (закрыта или
    # отменена) — «Восстановить» такую не вернёт, статус решает.
    archived_by_status: bool = False
    # Команды, участвующие в работе (поле Jira). Мультикомандность = участников
    # больше одной или единственный участник не совпадает с продуктовой командой.
    participating_teams: List[str] = []
    is_multi_team: bool = False
    # Режим планирования группы навязан мультикомандностью — переключать нельзя.
    planning_mode_locked: bool = False
    # Родитель, которого нет в этом списке (обычно чужая команда) — показываем
    # как контекст, чтобы было видно, из какой RFA растёт задача.
    parent_context: Optional["ParentContextSchema"] = None
    # Мультикомандная RFA или её эпик: сколько команд RFA уже взяли работу
    # (эпик команды в утверждённом сценарии текущего или будущего квартала
    # либо уже выполнен).
    # Только в ответе списка, кроме архива.
    multi_team_progress: Optional[MultiTeamProgressOut] = None
    # Служебный эпик (Дискавери внутри RFA): часы сверх родителя, в план — по галочке.
    is_service_epic: bool = False
    goals: Optional[str] = None
    quarter_label: Optional[str] = None
    # Parallel staffing overrides (NULL = inherit project default).
    parallel_count_analyst: Optional[int] = None
    parallel_count_dev: Optional[int] = None
    parallel_count_qa: Optional[int] = None
    # Вовлечённость, зафиксированная в фазе ресурсного плана (None — нет фиксации).
    involvement_analyst: Optional[float] = None
    involvement_dev: Optional[float] = None
    involvement_qa: Optional[float] = None
    involvement_launch: Optional[float] = None
    duration_analyst_days: Optional[float] = None
    duration_dev_days: Optional[float] = None
    duration_qa_days: Optional[float] = None
    duration_launch_days: Optional[float] = None
    # Current Jira values (for badge "Jira" vs "manual"). May lag local override.
    duration_analyst_days_jira: Optional[float] = None
    duration_dev_days_jira: Optional[float] = None
    duration_qa_days_jira: Optional[float] = None
    duration_launch_days_jira: Optional[float] = None
    # Часы по ролям из Jira (без ручной правки) — для «из Jira» в правке плана.
    estimate_analyst_hours_jira: Optional[float] = None
    estimate_dev_hours_jira: Optional[float] = None
    estimate_qa_hours_jira: Optional[float] = None
    estimate_opo_hours_jira: Optional[float] = None
    # Hierarchy flags for RFA-row expansion in UI.
    planning_mode: str = "whole"
    included_in_planning: bool = True
    # Включить «В план» нельзя (иначе 409): мультикомандная RFA с не архивными
    # детьми в бэклоге любой команды. В отличие от has_children_in_backlog
    # от фильтра списка не зависит.
    include_locked: bool = False
    in_plan_role: InPlanRole = "regular"
    has_parent_in_backlog: bool = False
    has_children_in_backlog: bool = False
    children: List[BacklogChildSchema] = []
    # Группа внутри команды: явная и разрешённая по лесенке.
    assigned_subgroup_id: Optional[str] = None
    subgroup_id: Optional[str] = None
    subgroup_source: Optional[str] = None
    # Спорные оценки: роли, где поля Jira дают разные значения и выбор не сделан,
    # и кандидаты для выбора по каждой такой роли.
    disputed_roles: List[str] = []
    estimate_candidates: dict[str, List[EstimateCandidateSchema]] = {}

    class Config:
        from_attributes = True


class LinkJiraRequest(BaseModel):
    jira_key: str


class RefreshResponse(BaseModel):
    created: int
    updated: int
    removed: int = 0  # kept at 0 for backward compat — no more auto-delete
    archived: int = 0
    restored: int = 0
    jira_refreshed: int = 0
    # Jira не подключена (нет данных доступа): обновлены только данные сервиса.
    jira_unavailable: bool = False


# === Helpers ===

async def _discover_field_id(jira, db: Session, setting_key: str, field_name: str) -> Optional[str]:
    """Return Jira custom field ID for field_name, caching result in AppSetting."""
    cached_setting = db.query(AppSetting).filter(AppSetting.key == setting_key).first()
    if cached_setting and cached_setting.value:
        return cached_setting.value
    try:
        fields = await jira.get_fields()
    except Exception:
        return None
    for f in fields:
        if f.get("name", "").strip().lower() == field_name.strip().lower():
            fid = f["id"]
            row = db.query(AppSetting).filter(AppSetting.key == setting_key).first()
            if row:
                row.value = fid
            else:
                db.add(AppSetting(key=setting_key, value=fid))
            db.flush()
            return fid
    return None


def _recompute_total(item: BacklogItem) -> None:
    """Пересчитать denormalized ``estimate_hours`` из per-role часов."""
    total = sum(
        v or 0
        for v in (
            item.estimate_analyst_hours,
            item.estimate_dev_hours,
            item.estimate_qa_hours,
            item.estimate_opo_hours,
        )
    )
    item.estimate_hours = total or None


def _approved_scenarios_for(db: Session, item_id: str) -> List[ScenarioRef]:
    """Return approved scenarios where this backlog item is included (checked).

    Empty list if the item is not allocated/included in any approved scenario.
    """
    rows = (
        db.query(PlanningScenario.id, PlanningScenario.name)
        .join(ScenarioAllocation, ScenarioAllocation.scenario_id == PlanningScenario.id)
        .filter(
            ScenarioAllocation.backlog_item_id == item_id,
            PlanningScenario.status == "approved",
            ScenarioAllocation.included_flag == True,
        )
        .distinct()
        .all()
    )
    return [ScenarioRef(id=i, name=n) for i, n in rows]


def _quarter_labels_bulk(db: Session, item_ids: list[str]) -> dict[str, str]:
    """Один запрос для всех archived items вместо N запросов."""
    if not item_ids:
        return {}
    rows = (
        db.query(
            ScenarioAllocation.backlog_item_id,
            PlanningScenario.quarter,
            PlanningScenario.year,
        )
        .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
        .filter(
            ScenarioAllocation.backlog_item_id.in_(item_ids),
            PlanningScenario.status == "approved",
            ScenarioAllocation.included_flag.is_(True),
        )
        .all()
    )
    return {
        bid: f"{q.replace('Q', '')} кв. {y}"
        for bid, q, y in rows
        if q and y
    }


def _estimate_disputes(
    issue: Optional[Issue],
) -> tuple[list[str], dict[str, list[EstimateCandidateSchema]]]:
    """Нерешённые споры оценки задачи: (роли, {роль: кандидаты})."""
    if issue is None or not issue.planned_hours_sources:
        return [], {}
    manual_roles = {
        r for r in ROLE_SETTING_KEYS
        if getattr(issue, f"planned_{r}_hours_manual") is not None
    }
    found = disputes_for(issue.planned_hours_sources, issue.planned_hours_choice, manual_roles)
    return list(found), {
        role: [EstimateCandidateSchema(**c.to_dict()) for c in cands]
        for role, cands in found.items()
    }


def _include_locked_ids(items: list[BacklogItem], lock_enabled: bool) -> set[str]:
    """Элементы, которые нельзя включить «В план».

    Мультикомандная RFA планируется только по Эпикам — пока блокировка
    включена в настройках (``lock_enabled``). Без эпиков она в сценарий не
    идёт вовсе: сначала команды заводят свои. Одно правило для признака
    в строке и для отказа при включении.
    """
    if not lock_enabled:
        return set()
    return {
        it.id for it in items if it.issue_id is not None and issue_is_multi_team(it.issue)
    }


def _in_plan_roles(
    db: Session, items: list[BacklogItem], locked_ids: set[str], lock_enabled: bool
) -> dict[str, InPlanRole]:
    """Роль переключателя «В план» у элементов — по тем же наборам, что отбор
    кандидатов в сценарии, по всему бэклогу.

    Список не видит всей группы: родителя чужой команды, с другой вкладки,
    утверждённого или выполненного, эпиков, спрятанных фильтром. Наборы
    считаются один раз на весь список, а не по строке, и только для задач
    строк и их родителей: есть ли у родителя дети, по-прежнему решает весь
    бэклог, так что роль та же, а весь бэклог на каждый ответ не перебирается.
    ``locked_ids`` — ``_include_locked_ids`` по этим же элементам и с той же
    настройкой блокировки ``lock_enabled``.
    """
    scope = {it.issue_id for it in items if it.issue_id is not None}
    scope |= {it.issue.parent_id for it in items if it.issue is not None and it.issue.parent_id}
    by_epics, whole_children = mode_group_ids(db, lock_enabled, scope)

    def role(item_id: str) -> InPlanRole:
        # Эпик RFA «целиком» не кандидат при любой галочке — даже если сам
        # ведёт свою группу.
        if item_id in whole_children:
            return "inert"
        if item_id in locked_ids:
            return "by_epics_locked"
        if item_id in by_epics:
            return "by_epics"
        return "regular"

    return {it.id: role(it.id) for it in items}


def _backlog_period(year: int | None, quarter: int | None) -> tuple[int, int]:
    if year is None and quarter is None:
        return current_quarter()
    if year is None or quarter is None:
        raise HTTPException(422, "Выберите год и квартал")
    return year, quarter


def _item_response(
    db: Session, item: BacklogItem, team: str | None = None, period: tuple[int, int] | None = None,
) -> BacklogItemResponse:
    """Ответ по одному элементу: утверждённые сценарии, блокировка и роль «В план»."""
    lock_enabled = multi_team_lock_enabled(db)
    locked_ids = _include_locked_ids([item], lock_enabled)
    response = _to_response(
        item,
        _approved_scenarios_for(db, item.id),
        include_locked=item.id in locked_ids,
        in_plan_role=_in_plan_roles(db, [item], locked_ids, lock_enabled)[item.id],
    )
    if item.issue and _initiative(item.issue):
        team = team or item.issue.team
        period = period or current_quarter()
        response.project_priorities = project_priorities(db, [item.issue_id], [team] if team else [], period)[item.issue_id]
        response.priority = response.project_priorities.get(team)
        people = people_for(item, team_sources(db, team, [item], period=period))
        for field in StagePeople.model_fields:
            setattr(response, field, getattr(people, field))
        response.subgroup_id = people.subgroup_id
        response.subgroup_ids = people.subgroup_ids
    return response


def _to_response(
    item: BacklogItem,
    approved_scenarios: Optional[List[ScenarioRef]] = None,
    quarter_label: Optional[str] = None,
    has_parent_in_backlog: bool = False,
    has_children_in_backlog: bool = False,
    children: Optional[List[BacklogChildSchema]] = None,
    *,
    # Одиночные ответы (после правки элемента) считают блокировку включённой —
    # это её значение по умолчанию; списки передают реальное.
    multi_team_lock: bool = True,
    parent_context: Optional[ParentContextSchema] = None,
    is_service_epic: bool = False,
    include_locked: bool = False,
    in_plan_role: InPlanRole = "regular",
    multi_team_progress: Optional[MultiTeamProgressOut] = None,
) -> BacklogItemResponse:
    scenarios = approved_scenarios or []
    issue = item.issue
    jira_in_progress = bool(issue and issue.status_category == "indeterminate")
    archived_by_status = bool(
        issue and (issue.status_category == "done" or is_cancel_like(issue))
    )
    is_multi_team = issue_is_multi_team(issue)
    disputed_roles, estimate_candidates = _estimate_disputes(issue)
    return BacklogItemResponse(
        id=item.id,
        title=item.title,
        project_id=item.project_id,
        team=(issue.team if issue else item.team),
        issue_id=item.issue_id,
        jira_key=issue.key if issue else None,
        priority=None if issue and issue.issue_type in EPICS and issue.parent_id else item.priority,
        estimate_hours=item.estimate_hours,
        estimate_analyst_hours=item.estimate_analyst_hours,
        estimate_dev_hours=item.estimate_dev_hours,
        estimate_qa_hours=item.estimate_qa_hours,
        estimate_opo_hours=item.estimate_opo_hours,
        opo_analyst_ratio=item.opo_analyst_ratio,
        impact=item.impact,
        risk=item.risk,
        archived_at=item.archived_at,
        in_work=bool(scenarios) or jira_in_progress,
        approved_scenarios=scenarios,
        assignee_employee_id=item.assignee_employee_id,
        assignee_display_name=(
            issue.assignee_display_name if (issue and issue.assignee_display_name) else
            (item.assignee.display_name if item.assignee else None)
        ),
        developer_employee_id=item.developer_employee_id,
        developer_display_name=item.developer.display_name if item.developer else None,
        customer=item.customer,
        cost_type=item.cost_type,
        jira_status=issue.status if issue else None,
        jira_status_category=issue.status_category if issue else None,
        jira_status_changed_at=issue.status_changed_at if issue else None,
        archived_by_status=archived_by_status,
        participating_teams=parse_participating_teams(issue.participating_teams) if issue else [],
        is_multi_team=is_multi_team,
        planning_mode_locked=is_multi_team and multi_team_lock,
        parent_context=parent_context,
        multi_team_progress=multi_team_progress,
        is_service_epic=is_service_epic,
        goals=issue.goals if issue else None,
        quarter_label=quarter_label,
        parallel_count_analyst=item.parallel_count_analyst,
        parallel_count_dev=item.parallel_count_dev,
        parallel_count_qa=item.parallel_count_qa,
        involvement_analyst=item.involvement_analyst,
        involvement_dev=item.involvement_dev,
        involvement_qa=item.involvement_qa,
        involvement_launch=item.involvement_launch,
        duration_analyst_days=item.duration_analyst_days,
        duration_dev_days=item.duration_dev_days,
        duration_qa_days=item.duration_qa_days,
        duration_launch_days=item.duration_launch_days,
        duration_analyst_days_jira=issue.duration_analyst_days if issue else None,
        duration_dev_days_jira=issue.duration_dev_days if issue else None,
        duration_qa_days_jira=issue.duration_qa_days if issue else None,
        duration_launch_days_jira=issue.duration_launch_days if issue else None,
        estimate_analyst_hours_jira=issue.planned_analyst_hours_jira if issue else None,
        estimate_dev_hours_jira=issue.planned_dev_hours_jira if issue else None,
        estimate_qa_hours_jira=issue.planned_qa_hours_jira if issue else None,
        estimate_opo_hours_jira=issue.planned_opo_hours_jira if issue else None,
        planning_mode=item.planning_mode,
        included_in_planning=item.included_in_planning,
        include_locked=include_locked,
        in_plan_role=in_plan_role,
        has_parent_in_backlog=has_parent_in_backlog,
        has_children_in_backlog=has_children_in_backlog,
        children=children or [],
        disputed_roles=disputed_roles,
        estimate_candidates=estimate_candidates,
    )


def _apply_backlog_subgroups(
    db: Session, rows: List[BacklogItemResponse]
) -> List[BacklogItemResponse]:
    """Дописать группу внутри команды в строки бэклога и их детей.

    Один резолвер на весь ответ — его кэши снимают поход в БД на каждую задачу.
    Команда без признака деления даёт пустой результат, строки не меняются.
    """
    issue_ids = [r.issue_id for r in rows if r.issue_id]
    issue_ids += [c.issue_id for r in rows for c in r.children]
    if not issue_ids:
        return rows
    issues = {
        i.id: i for i in db.query(Issue).filter(Issue.id.in_(set(issue_ids))).all()
    }
    resolver = SubgroupResolver(db)

    def fill(target, issue_id: Optional[str]) -> None:
        issue = issues.get(issue_id) if issue_id else None
        if issue is None:
            return
        target.assigned_subgroup_id = issue.assigned_subgroup_id
        resolution = resolver.resolve_for_issue(issue)
        target.subgroup_id = resolution.subgroup_id
        target.subgroup_source = resolution.source

    for row in rows:
        fill(row, row.issue_id)
        for child in row.children:
            fill(child, child.issue_id)
    return rows


def _approved_project_context(
    db: Session, rows: list[BacklogItemResponse], plans: dict[str, PlanningScenario],
    items: dict[str, BacklogItem], period: tuple[int, int],
) -> None:
    """Показываем актуальные этапы отдельно от утверждённых часов и назначений."""
    projects: dict[str, dict[str, BacklogItemResponse]] = {}
    for row in rows:
        if not row.issue_id or row.project_priorities is None:
            continue
        for ref in row.approved_scenarios:
            team = plans[ref.id].team
            if team and team in row.project_priorities:
                projects.setdefault(team, {})[row.issue_id] = row

    for team, parents in projects.items():
        # Этап в Jira может ещё не иметь карточки в бэклоге.
        stages = [
            (issue, item, link)
            for issue, item, link in (
                db.query(Issue, BacklogItem, ProjectStage)
                .outerjoin(BacklogItem, BacklogItem.issue_id == Issue.id)
                .outerjoin(ProjectStage, ProjectStage.issue_id == Issue.id)
                .options(joinedload(BacklogItem.assignee), joinedload(BacklogItem.developer))
                .filter(Issue.parent_id.in_(parents), Issue.team == team, Issue.issue_type.in_(EPICS),
                        BacklogItem.archived_at.is_(None))
                .order_by(Issue.key)
            )
            if issue.id not in items and _eligible(issue)
        ]
        cards = [items[pid] for pid in parents]
        cards.extend(item for _, item, _ in stages if item)
        sources = team_sources(db, team, cards, period=period)
        for issue, item, link in stages:
            if item:
                people = StagePeople.model_validate(people_for(item, sources), from_attributes=True)
            else:
                people = StagePeople(assignee_display_name=issue.assignee_display_name,
                                     developer_display_name=issue.developer_display_name)
            parent = parents[issue.parent_id]
            parent.children.append(BacklogChildSchema(
                id=item.id if item else f"stage:{issue.id}", issue_id=issue.id, key=issue.key,
                subgroup_id=issue.effective_subgroup_id,
                title=issue.summary or issue.key, team=team, issue_type=issue.issue_type, status=issue.status,
                stage_kind=resolved(issue, link), included_in_planning=False, **people.model_dump(),
            ))
            parent.has_children_in_backlog = True

        for pid, row in parents.items():
            # Не дополняем частично заполненный снимок участниками из другого периода.
            if len(row.approved_scenarios) != 1 or any((
                row.assignee_employee_id, row.assignee_display_name, row.developer_employee_id,
                row.developer_display_name, row.customer,
            )):
                continue
            project = items[pid]
            # Берём один состав целиком. Общая карточка другой команды не подходит.
            candidates = [(project, sources), (jira_source(project, sources), sources)]
            if row.team == team and not row.is_multi_team:
                candidates.append((project, {}))
            for source, mapping in candidates:
                if source is None:
                    continue
                current = people_for(source, mapping)
                if current.assignee_display_name or current.developer_display_name or current.customer:
                    row.current_people = StagePeople.model_validate(current, from_attributes=True)
                    row.current_people.people_source_key = source.issue.key
                    break


# === CRUD ===

@router.get("", response_model=List[BacklogItemResponse])
def list_backlog_items(
    project_id: Optional[str] = Query(None),
    view: str = Query("active", pattern="^(active|archived|in_work|quarterly)$"),
    teams: Optional[str] = Query(None, description="Comma-separated team codes to filter by"),
    subgroups: Optional[str] = Query(None, description="Группы внутри команды CSV"),
    db: Session = Depends(get_db),
    year: Annotated[int | None, Query(ge=2000, le=2099)] = None,
    quarter: Annotated[int | None, Query(ge=1, le=4)] = None,
):
    """Список бэклога с фильтром по виду.

    - ``active``: кандидаты, включая готовые этапы открытых проектов.
    - ``archived``: ``archived_at IS NOT NULL`` или статус done.
    - ``in_work``: включены в утверждённый сценарий или статус в работе.
    """
    period = _backlog_period(year, quarter)
    ParentIssue = aliased(Issue)
    query = (
        db.query(BacklogItem)
        .outerjoin(Issue, BacklogItem.issue_id == Issue.id)
        .outerjoin(ParentIssue, Issue.parent_id == ParentIssue.id)
        .options(
            joinedload(BacklogItem.issue).joinedload(Issue.project),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
    )
    if project_id is not None:
        query = query.filter(BacklogItem.project_id == project_id)

    teams_list = [t.strip() for t in (teams or "").split(",") if t.strip()]
    team = teams_list[0] if len(teams_list) == 1 else None
    sg_list = parse_subgroups_csv(subgroups)
    whole_teams = sgf.unrestricted_teams(db, teams_list, sg_list)
    if teams_list and view != "quarterly":
        by_team = or_(Issue.team.in_(teams_list),
                      and_(BacklogItem.issue_id.is_(None), BacklogItem.team.in_(teams_list)))
        if view == "archived":
            by_team = or_(by_team, and_(initiative_filter(), Issue.participating_teams.isnot(None)))
        query = query.filter(by_team)

    cancel_like = Issue.status.in_(list(CANCEL_STATUSES))

    if view == "archived":
        query = query.filter(or_(
            BacklogItem.archived_at.isnot(None), cancel_like, completed_for_archive(ParentIssue),
        ))
    elif view == "in_work":
        in_work_ids = (
            db.query(ScenarioAllocation.backlog_item_id)
            .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
            .filter(
                PlanningScenario.status == "approved",
                ScenarioAllocation.included_flag == True,
            )
            .distinct()
            .scalar_subquery()
        )
        query = query.filter(
            BacklogItem.archived_at.is_(None),
            or_(
                BacklogItem.id.in_(in_work_ids),
                Issue.status_category == "indeterminate",
            ),
            # Cancel-like статусы — в архив, не в «В работе»
            or_(
                BacklogItem.issue_id.is_(None),
                ~cancel_like,
            ),
        )
    elif view == "quarterly":
        # Утверждение относится к сценарию команды. В старых версиях в нём могли быть этапы.
        from app.services.project_quarters import approved_hours
        from app.services.allocation_estimates import effective_estimate_hours
        plans = {s.id: s for s in approved_period(db, *period, teams_list)}
        frozen = {s.id: approved_hours(db, s.id) for s in plans.values()}
        people = {s.id: approved_projects(db, s.id, s.team) for s in plans.values()}
        selected: dict[str, list[ScenarioRef]] = {}
        hours: dict[str, dict[str, float]] = {}
        approved_groups: dict[str, list[str]] = {}
        allocations = db.query(ScenarioAllocation).options(joinedload(ScenarioAllocation.backlog_item)
                                                           .joinedload(BacklogItem.issue)).filter(
            ScenarioAllocation.scenario_id.in_(list(plans)), ScenarioAllocation.included_flag.is_(True),
        ).all()
        visible = sgf.approved_group_hours(db, allocations, {k: plan.team for k, plan in plans.items()},
                                           sg_list, whole_teams)
        for alloc in allocations:
            if alloc.id not in visible:
                continue
            plan = plans[alloc.scenario_id]
            bid = alloc.backlog_item_id
            selected.setdefault(bid, []).append(ScenarioRef(id=plan.id, name=plan.name))
            snapshot = frozen[plan.id].get(bid)
            values = snapshot if snapshot is not None else effective_estimate_hours(alloc)
            saved = people[plan.id].get(bid)
            if saved and saved.people.subgroup_ids is not None:
                approved_groups.setdefault(bid, []).extend(saved.people.subgroup_ids)
                if visible[alloc.id] is not None:
                    parts = saved.people.subgroup_hours
                    chosen = parts.keys() & set(sg_list)
                    values = {role: sum(parts[g].get(role, 0) for g in chosen) for role in team_estimates.ROLES}
            total = hours.setdefault(bid, {})
            for role, value in values.items():
                total[role] = total.get(role, 0) + value
        query = query.filter(BacklogItem.id.in_(list(selected)))

    items = active_items(db, teams_list, project_id) if view == "active" else query.all()
    if view == "archived" and teams_list:
        items = [it for it in items if not it.issue or it.issue.team in teams_list or
                 any(_participates(it.issue, name) for name in teams_list)]

    # До построения дерева отбираем проект и его этапы вместе. Отдельно
    # утверждённые в старом плане этапы уже отобраны по своей группе выше.
    by_team_groups = {}
    if sg_list or len(teams_list) > 1:
        from app.models import Team
        split = db.query(Team.name).filter(Team.has_subgroups.is_(True))
        if teams_list:
            split = split.filter(Team.name.in_(teams_list))
        roots = [it.issue for it in items if it.issue and _initiative(it.issue)]
        for name, in split:
            by_team_groups[name] = project_groups(db, name, roots, None if view == "quarterly" else period)
    if sg_list and view != "quarterly":
        wanted = set(sg_list)

        def matches_group(it):
            issue = it.issue
            if not issue:
                return it.team in whole_teams or sgf.NO_SUBGROUP_TOKEN in wanted
            if issue.team in whole_teams or (_initiative(issue) and any(
                _participates(issue, name) for name in whole_teams
            )):
                return True
            if _initiative(issue):
                return any(wanted.intersection(ids[issue.id] or [sgf.NO_SUBGROUP_TOKEN])
                           for ids in by_team_groups.values() if issue.id in ids)
            groups = by_team_groups.get(issue.team, {})
            if issue.parent_id in groups:
                return bool(wanted.intersection(groups[issue.parent_id] or [sgf.NO_SUBGROUP_TOKEN]))
            return (issue.effective_subgroup_id or sgf.NO_SUBGROUP_TOKEN) in wanted

        items = [i for i in items if matches_group(i)]

    # Скрываем явные leaf-типы (HierarchyRule с is_container=False).
    # Служебные эпики (Дискавери внутри RFA) — не инициативы, но остаются
    # дочерней строкой своей RFA: у них есть галочка «В план».
    rules = load_rules(db)

    def _rule_args(issue: Issue) -> dict:
        return {
            "project_key": issue.project.key if issue.project else "",
            "issue_type": issue.issue_type or "",
            "has_parent": issue.parent_id is not None,
        }

    def _item_is_leaf(it: BacklogItem) -> bool:
        if it.issue_id is None or it.issue is None:
            return False
        return is_explicit_leaf(rules, **_rule_args(it.issue))

    service_ids = {
        it.id
        for it in items
        if it.issue_id is not None
        and it.issue is not None
        and is_service_epic(rules, **_rule_args(it.issue))
    }
    # Родитель не в этом списке (чужая команда, архив) — служебный эпик идёт
    # корнем с контекстом родителя: он кандидат в сценарии своей команды.
    if view != "quarterly":
        items = [it for it in items if it.id in service_ids or not _item_is_leaf(it)]

    if view == "active":
        items.sort(key=lambda i: (i.created_at, i.id))
    else:
        items.sort(key=lambda i: i.title or "")

    # Hierarchy: build issue_id → parent_id map и issue_id → BacklogItem map.
    issue_id_to_item: dict[str, BacklogItem] = {
        bi.issue_id: bi for bi in items if bi.issue_id is not None
    }
    backlog_issue_ids = set(issue_id_to_item.keys())

    if backlog_issue_ids:
        issue_rows = db.query(Issue.id, Issue.parent_id).filter(Issue.id.in_(backlog_issue_ids)).all()
        parent_map = {iid: pid for iid, pid in issue_rows}
        parents_in_backlog = {pid for pid in parent_map.values() if pid is not None and pid in backlog_issue_ids}
    else:
        parent_map = {}
        parents_in_backlog = set()

    # Дочерние issue_id (те, чей parent тоже в backlog) — скрываем из flat-списка.
    child_issue_ids = {
        iid for iid, pid in parent_map.items()
        if view != "quarterly" and pid is not None and pid in backlog_issue_ids
    }

    # Фильтруем: оставляем только корни (не дочки).
    visible_items = [bi for bi in items if bi.issue_id not in child_issue_ids]

    # Блокировку и роль «В план» решает весь бэклог, а не этот список:
    # фильтр команды прячет дочек чужой команды, вкладка — родителя.
    lock_enabled = multi_team_lock_enabled(db)
    locked_ids = _include_locked_ids(items, lock_enabled)
    roles = _in_plan_roles(db, items, locked_ids, lock_enabled)

    # «В работе у K из N»: мультикомандные RFA списка и родители эпиков вне
    # списка — одним расчётом на весь ответ. В архиве плашки нет.
    progress_by_rfa: dict[str, RfaProgress] = {}
    if view != "archived":
        rfa_candidates = {
            it.issue.id for it in items if it.issue is not None and issue_is_multi_team(it.issue)
        }
        rfa_candidates |= {
            pid for pid in parent_map.values() if pid is not None and pid not in backlog_issue_ids
        }
        progress_by_rfa = multi_team_progress(db, rfa_candidates)

    def _progress(item: BacklogItem) -> Optional[MultiTeamProgressOut]:
        issue = item.issue
        if issue is None or not progress_by_rfa:
            return None
        return MultiTeamProgressOut.from_row(row_progress(
            progress_by_rfa, issue_id=issue.id, parent_id=issue.parent_id,
            team=team if team and _initiative(issue) else issue.team,
        ))

    # Строим Map: parent_issue_id → List[BacklogChildSchema].
    children_map: dict[str, list[BacklogChildSchema]] = {}
    for iid, pid in parent_map.items():
        if view == "quarterly" or pid is None or pid not in backlog_issue_ids:
            continue
        child_bi = issue_id_to_item[iid]
        child_issue = child_bi.issue
        child_disputed, child_candidates = _estimate_disputes(child_issue)
        schema = BacklogChildSchema(
            id=child_bi.id,
            issue_id=iid,
            key=child_issue.key if child_issue else iid,
            title=child_bi.title,
            priority=None if child_issue and child_issue.issue_type in EPICS else child_bi.priority,
            team=child_issue.team if child_issue else None,
            issue_type=child_issue.issue_type if child_issue else None,
            status=child_issue.status if child_issue else None,
            included_in_planning=child_bi.included_in_planning,
            include_locked=child_bi.id in locked_ids,
            in_plan_role=roles[child_bi.id],
            is_service_epic=child_bi.id in service_ids,
            estimate_hours=child_bi.estimate_hours,
            estimate_analyst_hours=child_bi.estimate_analyst_hours,
            estimate_dev_hours=child_bi.estimate_dev_hours,
            estimate_qa_hours=child_bi.estimate_qa_hours,
            estimate_opo_hours=child_bi.estimate_opo_hours,
            disputed_roles=child_disputed,
            estimate_candidates=child_candidates,
            multi_team_progress=_progress(child_bi),
        )
        children_map.setdefault(pid, []).append(schema)

    def _hierarchy_flags(item: BacklogItem):
        iid = item.issue_id
        if iid is None:
            return False, False
        parent_id = parent_map.get(iid)
        has_parent = parent_id is not None and parent_id in backlog_issue_ids
        has_children = iid in parents_in_backlog
        return has_parent, has_children

    def _children_for(item: BacklogItem) -> list[BacklogChildSchema]:
        if item.issue_id is None:
            return []
        return children_map.get(item.issue_id, [])

    # Родители, которых нет в этом списке (обычно чужая команда) — показываем
    # строкой контекста, чтобы было видно, из какой RFA растёт задача.
    outside_parent_ids = {
        pid
        for iid, pid in parent_map.items()
        if pid is not None and pid not in backlog_issue_ids and iid not in child_issue_ids
    }
    ranks = project_priorities(db, backlog_issue_ids | outside_parent_ids, teams_list, period)
    choices = team_choices(db, team)
    external = {i.issue_id: i for i in db.query(BacklogItem).filter(
        BacklogItem.issue_id.in_(outside_parent_ids & ranks.keys())
    )} if outside_parent_ids else {}
    sources = team_sources(db, team, [*items, *external.values()], period=period,
                           contexts=outside_parent_ids & ranks.keys(), historical=view == "quarterly")

    def fill_people(target, item):
        people = people_for(item, sources)
        for field in StagePeople.model_fields:
            setattr(target, field, getattr(people, field))
        if item.issue_id in ranks:
            target.subgroup_id = people.subgroup_id
            target.subgroup_ids = people.subgroup_ids
            if not team and by_team_groups:
                ids = [g for values in by_team_groups.values() for g in values.get(item.issue_id, [])]
                target.subgroup_ids = ids
                target.subgroup_id = ids[0] if len(ids) == 1 else None
            if team and team in ranks[item.issue_id] and item.archived_at is None:
                target.project_included = project_available(item, choices, lock_enabled)

    parent_context_map: dict[str, ParentContextSchema] = {}
    if outside_parent_ids:
        for parent in (
            db.query(Issue).filter(Issue.id.in_(list(outside_parent_ids))).all()
        ):
            parent_context_map[parent.id] = ParentContextSchema(
                key=parent.key,
                title=parent.summary or parent.key,
                team=parent.team,
                is_multi_team=issue_is_multi_team(parent),
                project_priorities=ranks.get(parent.id),
            )
            if parent.id in external:
                fill_people(parent_context_map[parent.id], external[parent.id])
            elif sources.get(parent.id):
                # У исторического этапа может не быть карточки инициативы в бэклоге.
                source = sources[parent.id]
                context = parent_context_map[parent.id]
                fill_people(context, source)
                context.people_source_key = source.issue.key
                context.subgroup_id = source.issue.effective_subgroup_id

    def _parent_context(item: BacklogItem) -> Optional[ParentContextSchema]:
        if item.issue_id is None:
            return None
        parent_id = parent_map.get(item.issue_id)
        context = parent_context_map.get(parent_id) if parent_id else None
        if context and context.project_priorities is not None and (
            item.issue.issue_type not in EPICS or item.issue.team not in context.project_priorities
        ):
            return context.model_copy(update={"project_priorities": None})
        return context

    def apply_priorities(rows):
        _apply_backlog_subgroups(db, rows)
        for row in rows:
            if row.issue_id:
                fill_people(row, issue_id_to_item[row.issue_id])
            for child in row.children:
                fill_people(child, issue_id_to_item[child.issue_id])
            if row.issue_id in ranks:
                values = ranks[row.issue_id]
                row.project_priorities = values
                row.include_locked = False
                row.in_plan_role = "regular"
                if row.project_included is not None:
                    row.included_in_planning = row.project_included
                if view == "active":
                    team_estimates.rollup(row)
                row.priority = next(iter(values.values())) if len(values) == 1 else None
        return rows

    if view == "quarterly":
        label = f"{period[1]} кв. {period[0]}"
        result = apply_priorities([
            _to_response(i, selected[i.id], label, parent_context=_parent_context(i),
                         multi_team_progress=_progress(i))
            for i in visible_items
        ])
        for row in result:
            if row.id in approved_groups:
                row.subgroup_ids = list(dict.fromkeys(approved_groups[row.id]))
                row.subgroup_id = row.subgroup_ids[0] if len(row.subgroup_ids) == 1 else None
            for role, value in hours[row.id].items():
                setattr(row, f"estimate_{role}_hours", value)
            row.estimate_hours = sum(hours[row.id].values())
            if len(row.approved_scenarios) == 1:
                snapshot = people[row.approved_scenarios[0].id].get(row.id)
                if snapshot:
                    row.priority = snapshot.priority
                    row.subgroup_hours = snapshot.people.subgroup_hours
                    for field in StagePeople.model_fields:
                        setattr(row, field, getattr(snapshot.people, field))
        _approved_project_context(db, result, plans, issue_id_to_item, period)
        return result
    if view == "in_work":
        labels = _quarter_labels_bulk(db, [i.id for i in visible_items])
        return apply_priorities([
            _to_response(
                i, _approved_scenarios_for(db, i.id), labels.get(i.id),
                *_hierarchy_flags(i), _children_for(i),
                multi_team_lock=lock_enabled, parent_context=_parent_context(i),
                is_service_epic=i.id in service_ids,
                include_locked=i.id in locked_ids,
                in_plan_role=roles[i.id],
                multi_team_progress=_progress(i),
            )
            for i in visible_items
        ])
    if view == "archived":
        labels = _quarter_labels_bulk(db, [i.id for i in visible_items])
        return apply_priorities([
            _to_response(
                i, None, labels.get(i.id), *_hierarchy_flags(i), _children_for(i),
                multi_team_lock=lock_enabled, parent_context=_parent_context(i),
                is_service_epic=i.id in service_ids,
                include_locked=i.id in locked_ids,
                in_plan_role=roles[i.id],
            )
            for i in visible_items
        ])
    return apply_priorities([
        _to_response(
            i, None, None, *_hierarchy_flags(i), _children_for(i),
            multi_team_lock=lock_enabled, parent_context=_parent_context(i),
            is_service_epic=i.id in service_ids,
            include_locked=i.id in locked_ids,
            in_plan_role=roles[i.id],
            multi_team_progress=_progress(i),
        )
        for i in visible_items
    ])


@router.get("/minor-changes-summary")
def minor_changes_summary_endpoint(
    teams: Optional[str] = Query(None, description="Команды шапки, через запятую"),
    db: Session = Depends(get_db),
):
    """Минорные изменения по командам: открыто, с оценкой (часы по ролям),
    без оценки, запас на текущий квартал и список задач. Только чтение."""
    year, quarter = current_quarter()
    teams_list = [t.strip() for t in (teams or "").split(",") if t.strip()]
    blocks = minor_changes_summary(db, teams_list or None, year, quarter)
    return {"year": year, "quarter": quarter, "teams": blocks}


@router.post("", response_model=BacklogItemResponse, status_code=201)
def create_backlog_item(
    data: BacklogItemCreate,
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Добавить элемент в бэклог."""
    repo = BaseRepository(BacklogItem, db)
    item = repo.create(data.model_dump())
    _recompute_total(item)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog"]})
    db.refresh(item)
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == item.id)
        .first()
    )
    return _to_response(item)


def _backlog_candidate_filter():
    """Фильтр задач-кандидатов в бэклог (целевые + инициативы)."""
    return or_(
        Issue.assigned_category == BACKLOG_CATEGORY,
        Issue.category == BACKLOG_CATEGORY,
    )


async def _perform_refresh(
    db: Session,
    http_request: Optional[Request],
    on_progress: Optional[Callable[[int, int, Optional[str]], Awaitable[None]]] = None,
    only_keys: Optional[List[str]] = None,
) -> RefreshResponse:
    """Перечитать с Jira задачи-кандидаты в бэклог и синкнуть BacklogItem.

    Шаги:
      1) Собираем ключи активных/новых кандидатов для похода в Jira
         (архивные элементы бэклога не перечитываем — их поля в анализе не
         участвуют, restore/archive решается локально по резолверу).
      2) ОДИН поход в Jira: ``SyncService.refresh_issues_by_keys`` тянет
         свежие плановые часы / impact / risk / цели / команду + исполнителя
         + заказчика + тип затрат сразу (через ``extra_field_ids`` и коллбек
         ``on_issue``, который обновляет BacklogItem на предзагруженных
         справочниках — без N+1). Если связь с Jira не настроена, шаг
         пропускается и работа продолжается на локальных данных.
      3) Резолвер выступает source of truth и по ходу лечит drift между
         ``assigned_category`` и денормализованным ``category``.
      4) Синк BacklogItem через ``BacklogService.sync_from_issue``.

    ``on_progress(matched, total, current_key)`` — async-коллбек для SSE.

    ``only_keys`` — обновить не весь список, а только эти задачи (кнопка
    «Обновить видимые»). Остальные строки не трогаем вовсе: ни в Jira за
    ними не ходим, ни в архив по ним не переводим.

    Возвращает счётчики created / updated / archived / restored / jira_refreshed
    и признак ``jira_unavailable`` — Jira не настроена, шаг 2 пропущен.
    Исключения (``CancelledError`` / ``JiraClientError``) пробрасываются —
    их разбирает вызывающий эндпоинт.
    """
    resolver = CategoryResolver(db)
    svc = BacklogService(db)
    jira_refreshed = 0

    # Креды — как у всего синка: настройки в базе, иначе конфиг сервера.
    # Проверка только по базе молча пропускала поход в Jira, если токен
    # задан в конфиге.
    try:
        jira_client: Optional[JiraClient] = JiraClient.from_db(db)
    except JiraClientError:
        jira_client = None

    # 1) Ключи для Jira — кандидаты, кроме архивных элементов бэклога.
    archived_issue_ids = {
        iid for (iid,) in db.query(BacklogItem.issue_id)
        .filter(BacklogItem.issue_id.isnot(None), BacklogItem.archived_at.isnot(None))
        .all()
    }
    wanted = set(only_keys) if only_keys else None
    fetch_keys = [
        key for (iid, key) in db.query(Issue.id, Issue.key)
        .filter(_backlog_candidate_filter()).all()
        if iid not in archived_issue_ids and (wanted is None or key in wanted)
    ]

    # 2) Один поход в Jira за всеми нужными полями сразу.
    if fetch_keys and jira_client is not None:
        async with jira_client as jira:
            customer_field_id = await _discover_field_id(
                jira, db, "jira_customer_field_id", "Заказчик (user)"
            )
            cost_type_field_id = await _discover_field_id(
                jira, db, "jira_cost_type_field_id", "Тип затрат"
            )

            # Предзагрузка справочников одним запросом каждый (без N+1).
            backlog_by_issue = {
                bi.issue_id: bi
                for bi in db.query(BacklogItem)
                .filter(BacklogItem.issue_id.isnot(None)).all()
            }
            emp_by_account = {
                e.jira_account_id: e
                for e in db.query(Employee)
                .filter(Employee.jira_account_id.isnot(None)).all()
            }

            def on_issue(jira_issue, issue_row: Issue) -> None:
                item = backlog_by_issue.get(issue_row.id)
                if item is None:
                    return
                # Исполнитель — если его не выбрали в сценарии вручную. Учётку
                # берём из строки задачи: синк уже заменил учётку слитой карточки.
                apply_jira_assignee(item, issue_row.assignee_account_id, emp_by_account)
                # Заказчик
                if customer_field_id and not item.customer_manual:
                    raw = (jira_issue.fields._extra or {}).get(customer_field_id)
                    item.customer = (
                        (raw.get("displayName") or raw.get("name"))
                        if isinstance(raw, dict) else None
                    )
                # Тип затрат
                if cost_type_field_id:
                    raw = (jira_issue.fields._extra or {}).get(cost_type_field_id)
                    if isinstance(raw, dict):
                        item.cost_type = raw.get("value") or raw.get("name")
                    elif isinstance(raw, str):
                        item.cost_type = raw
                    else:
                        item.cost_type = None

            checker = None
            if http_request is not None:
                async def checker():
                    return await http_request.is_disconnected()

            service = SyncService(db, jira, cancel_check=checker)
            extra_ids = [f for f in (customer_field_id, cost_type_field_id) if f]
            matched, _total = await service.refresh_issues_by_keys(
                fetch_keys,
                extra_field_ids=extra_ids,
                on_issue=on_issue,
                on_progress=on_progress,
            )
            jira_refreshed = matched
        db.commit()

    # 3) Перечитать кандидатов заново — их ``planned_*`` / impact / risk
    #    теперь актуальны. Сессия могла истечь атрибуты после commit в шаге 2.
    candidates_q = db.query(Issue).filter(_backlog_candidate_filter())
    if wanted:
        candidates_q = candidates_q.filter(Issue.key.in_(list(wanted)))
    candidates = candidates_q.all()
    created = 0
    updated = 0
    archived = 0
    restored = 0

    for issue in candidates:
        resolved = resolver.resolve_for_issue(issue).category_code
        if issue.category != resolved:
            issue.category = resolved
        if resolved != BACKLOG_CATEGORY:
            continue
        existing = (
            db.query(BacklogItem).filter_by(issue_id=issue.id).one_or_none()
        )
        was_archived = existing is not None and existing.archived_at is not None
        was_present = existing is not None
        svc.sync_from_issue(issue)
        if was_present:
            updated += 1
            if was_archived and existing.archived_at is None:
                restored += 1
        else:
            created += 1

    # Items that used to be backlog but Jira category moved away → archive.
    stale_q = (
        db.query(BacklogItem)
        .options(joinedload(BacklogItem.issue))
        .filter(BacklogItem.issue_id.isnot(None))
    )
    if wanted:
        stale_q = stale_q.join(Issue, Issue.id == BacklogItem.issue_id).filter(
            Issue.key.in_(list(wanted))
        )
    stale_items = stale_q.all()
    for item in stale_items:
        if item.issue is None:
            continue
        resolved = resolver.resolve_for_issue(item.issue).category_code
        if resolved in TRACKED_CATEGORIES or stage_parent(item.issue):
            continue
        if item.archived_at is None:
            svc.sync_from_issue(item.issue)
            archived += 1

    db.commit()
    return RefreshResponse(
        created=created,
        updated=updated,
        archived=archived,
        restored=restored,
        jira_refreshed=jira_refreshed,
        jira_unavailable=jira_client is None,
    )


@router.post("/refresh-from-jira", response_model=RefreshResponse, dependencies=[Depends(db_on_loop_allowed)])
async def refresh_from_jira(
    http_request: Request,
    db: Session = Depends(get_db),
):
    """Перечитать с Jira кандидатов в бэклог (блокирующий вариант)."""
    ensure_sync_allowed(db)
    try:
        return await _perform_refresh(db, http_request)
    except asyncio.CancelledError:
        raise HTTPException(status_code=499, detail="Refresh cancelled by client")
    except JiraClientError as e:
        raise HTTPException(status_code=502, detail=f"Jira error: {e}")


class RefreshScope(BaseModel):
    """Какие задачи обновлять. Пусто — весь список целевых задач."""

    keys: List[str] = []


@router.post("/refresh-from-jira/stream", dependencies=[Depends(db_on_loop_allowed)])
async def refresh_from_jira_stream(
    http_request: Request,
    scope: Optional[RefreshScope] = None,
    db: Session = Depends(get_db),
):
    """SSE-стрим прогресса «Обновить с Jira».

    События: ``progress`` (matched / total / current_key) по ходу похода в
    Jira, ``done`` с финальными счётчиками, ``error`` — ошибка,
    ``cancelled`` — клиент оборвал соединение (кнопка «Прервать»).
    """
    ensure_sync_allowed(db)

    async def event_gen():
        queue: asyncio.Queue = asyncio.Queue()

        async def on_progress(matched: int, total: int, current_key: Optional[str]) -> None:
            await queue.put({
                "type": "progress",
                "matched": matched,
                "total": total,
                "current_key": current_key,
            })

        async def run() -> None:
            try:
                result = await _perform_refresh(
                    db, http_request, on_progress=on_progress,
                    only_keys=(scope.keys if scope and scope.keys else None),
                )
                await queue.put({
                    "type": "done",
                    "created": result.created,
                    "updated": result.updated,
                    "archived": result.archived,
                    "restored": result.restored,
                    "jira_refreshed": result.jira_refreshed,
                    "jira_unavailable": result.jira_unavailable,
                })
            except asyncio.CancelledError:
                await queue.put({"type": "cancelled"})
                raise
            except JiraClientError as e:
                await queue.put({"type": "error", "detail": f"Jira error: {e}"})
            except Exception as e:
                await queue.put({"type": "error", "detail": str(e)})

        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
                if event["type"] in ("done", "error", "cancelled"):
                    break
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

    return StreamingResponse(event_gen(), media_type="text/event-stream")


from app.services import team_estimates
router.include_router(team_estimates.router)


@router.get("/stages")
def list_project_stages(
    team: str = Query(min_length=1, max_length=200), db: Session = Depends(get_db),
    year: Annotated[int | None, Query(ge=2000, le=2099)] = None,
    quarter: Annotated[int | None, Query(ge=1, le=4)] = None,
    subgroups: str | None = None,
):
    """Этапы, кандидаты и инициативы без эпика выбранной команды."""
    return stage_index(db, team, _backlog_period(year, quarter), parse_subgroups_csv(subgroups))


@router.put("/stages/{key}")
def set_project_stage(
    key: str, data: StageEdit, db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Сохранить этапы внутри сервиса без записи в Jira."""
    save_stage(db, key, data)
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["issues", "backlog", "planning", "projects"]})
    return {"ok": True}


@router.get("/{item_id}", response_model=BacklogItemResponse)
def get_backlog_item(
    item_id: str,
    db: Session = Depends(get_db),
    year: Annotated[int | None, Query(ge=2000, le=2099)] = None,
    quarter: Annotated[int | None, Query(ge=1, le=4)] = None,
    team: str | None = None,
):
    """Получить один элемент бэклога по id."""
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == item_id)
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Backlog item not found")
    return _item_response(db, item, team, _backlog_period(year, quarter))


@router.patch("/{item_id}", response_model=BacklogItemResponse)
def update_backlog_item(
    item_id: str,
    data: BacklogItemUpdate,
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
    current_user=Depends(get_current_user),
):
    """Частичное обновление элемента бэклога.

    Часы по ролям у Jira-задачи — это её ручное значение (живёт в задаче):
    пишем через правку плана с записью в журнал, копия в строке пересчитается
    оттуда. Прямая запись в копию затиралась бы следующим синком.
    """
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == item_id)
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="Backlog item not found")

    patch = data.model_dump(exclude_unset=True)
    if "priority" in patch and item.issue and (
        _initiative(item.issue) or (item.issue.issue_type in EPICS and item.issue.parent_id)
    ):
        raise HTTPException(409, "Укажите приоритет в строке проекта для выбранной команды")
    people_fields = {"assignee_employee_id", "developer_employee_id", "customer"}
    if item.issue and _initiative(item.issue) and people_fields.intersection(patch):
        raise HTTPException(409, "Укажите участников проекта для выбранной команды")
    if item.issue and getattr(current_user, "role", None) == "manager" and item.issue.team != current_user.default_team:
        raise HTTPException(403, "Изменять можно только задачи своей команды")
    if not patch:
        return _item_response(db, item)

    if people_fields.intersection(patch):
        validate_people(db, item, patch)

    role_hours = {
        role: patch.pop(f"estimate_{role}_hours")
        for role in PLAN_ROLES
        if f"estimate_{role}_hours" in patch
    }
    if role_hours and item.issue_id is not None:
        # Коммитит и сам выравнивает копию часов и итог в строке. Идёт до
        # остальных полей: выравнивание перетягивает из задачи и название,
        # вовлечённость, длительности — правка из этого же запроса не должна
        # им затереться.
        PlanEditService(db).edit(
            item.issue_id, role_hours, "Правка в списке бэклога",
            user_id=current_user.id,
        )
        role_hours = {}
        entities = ["issues", "backlog"]
    else:
        entities = ["backlog"]
    if people_fields.intersection(data.model_fields_set):
        apply_people(db, item, {name: patch.pop(name) for name in people_fields if name in patch})
        entities.extend(["planning", "resource_planning"])
    for key, value in patch.items():
        setattr(item, key, value)
    for role, value in role_hours.items():
        setattr(item, f"estimate_{role}_hours", value)
    if "priority" in patch:
        entities.append("projects")
    if any(key.startswith("estimate_") for key in patch) or role_hours:
        _recompute_total(item)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": entities})
    db.refresh(item)
    return _item_response(db, item)


@router.delete("/{item_id}")
def delete_backlog_item(
    item_id: str,
    db: Session = Depends(get_db),
):
    """Удалить элемент бэклога.

    Каскадно удаляет связанные ``ScenarioAllocation`` у ``draft``-сценариев.
    Если хотя бы один ``approved``-сценарий ссылается на элемент — 409, чтобы
    не дропать согласованный план молча. В ответе перечислим имена таких
    сценариев, чтобы UI мог показать, что блокирует удаление.
    """
    repo = BaseRepository(BacklogItem, db)
    item = repo.get(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Backlog item not found")

    approved_scenarios = (
        db.query(PlanningScenario)
        .join(ScenarioAllocation, ScenarioAllocation.scenario_id == PlanningScenario.id)
        .filter(
            ScenarioAllocation.backlog_item_id == item_id,
            PlanningScenario.status == "approved",
        )
        .distinct()
        .all()
    )
    if approved_scenarios:
        raise HTTPException(
            status_code=409,
            detail={
                "message": (
                    "Backlog item is referenced by approved planning scenarios; "
                    "revert them to draft or remove the item from each scenario first."
                ),
                "blocking_scenarios": [
                    {"id": s.id, "name": s.name} for s in approved_scenarios
                ],
            },
        )

    affected = (
        db.query(PlanningScenario)
        .join(ScenarioAllocation, ScenarioAllocation.scenario_id == PlanningScenario.id)
        .filter(ScenarioAllocation.backlog_item_id == item_id)
        .distinct()
        .all()
    )
    allocations_removed = (
        db.query(ScenarioAllocation)
        .filter(ScenarioAllocation.backlog_item_id == item_id)
        .delete(synchronize_session=False)
    )

    repo.delete(item)
    db.commit()
    return {
        "status": "deleted",
        "id": item_id,
        "allocations_removed": allocations_removed,
        "affected_scenarios": [{"id": s.id, "name": s.name} for s in affected],
    }


@router.post("/{item_id}/link-jira", response_model=BacklogItemResponse)
def link_jira(
    item_id: str,
    body: LinkJiraRequest,
    db: Session = Depends(get_db),
):
    """Привязать ручной BacklogItem к Jira-задаче.

    Перетягивает title / project_id / per-role estimates / impact / risk
    из Issue. Локальные ``priority`` / ``opo_analyst_ratio`` не трогаются.
    """
    item = (
        db.query(BacklogItem)
        .filter(BacklogItem.id == item_id)
        .first()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Backlog item not found")

    issue = db.query(Issue).filter_by(key=body.jira_key).first()
    if issue is None:
        raise HTTPException(
            status_code=404,
            detail=f"Issue {body.jira_key} not found locally — run sync first",
        )

    # Ensure one-to-one constraint not violated.
    other = (
        db.query(BacklogItem)
        .filter(BacklogItem.issue_id == issue.id, BacklogItem.id != item.id)
        .first()
    )
    if other is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Issue {body.jira_key} is already linked to another backlog item"
            ),
        )

    item.issue_id = issue.id
    # Pull estimates from issue (overwrite local values per spec).
    item.title = issue.summary
    item.project_id = issue.project_id
    item.estimate_analyst_hours = issue.planned_analyst_hours
    item.estimate_dev_hours = issue.planned_dev_hours
    item.estimate_qa_hours = issue.planned_qa_hours
    item.estimate_opo_hours = issue.planned_opo_hours
    item.impact = issue.impact
    item.risk = issue.risk
    _recompute_total(item)
    db.commit()
    # Reload with joined issue for response.
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == item_id)
        .first()
    )
    return _item_response(db, item)


@router.post("/{item_id}/unlink-jira", response_model=BacklogItemResponse)
def unlink_jira(
    item_id: str,
    db: Session = Depends(get_db),
):
    """Сбросить связь BacklogItem с Jira-задачей.

    ``issue_id`` обнуляется, локальные оценки сохраняются — PM может
    допилить их вручную.
    """
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == item_id)
        .first()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Backlog item not found")

    if item.issue is not None:
        item.team = item.issue.team
    item.issue_id = None
    db.commit()
    db.refresh(item)
    return _item_response(db, item)


@router.post("/{item_id}/archive", response_model=BacklogItemResponse)
def archive_backlog_item(
    item_id: str,
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Архивировать инициативу — скрыть из активного бэклога.

    Прошлые утверждения сохраняем. Участие в актуальном плане защищаем.
    """
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == item_id)
        .first()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Backlog item not found")

    if item.archived_at is None and item.issue and _initiative(item.issue):
        # Утверждение прошлого квартала не блокирует архив. Защищаем также старые этапы.
        from app.services.project_stages import project_period
        begin_plan_change(db)
        db.query(Issue).filter_by(id=item.issue_id).with_for_update().one()
        plans = (db.query(PlanningScenario)
                 .join(ScenarioAllocation, ScenarioAllocation.scenario_id == PlanningScenario.id)
                 .join(BacklogItem, BacklogItem.id == ScenarioAllocation.backlog_item_id)
                 .join(Issue, Issue.id == BacklogItem.issue_id)
                 .filter(ScenarioAllocation.included_flag.is_(True),
                         or_(Issue.id == item.issue_id, and_(Issue.parent_id == item.issue_id,
                                                            Issue.issue_type.in_(EPICS)))))
        if any(s.status == "draft" or (project_period(s) or current_quarter()) >= current_quarter()
               for s in plans):
            raise HTTPException(409, "Проект выбран в черновике или включён в текущий либо будущий план")
        item.archived_at = datetime.utcnow()
        db.commit()
        event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog", "planning", "projects"]})
    elif item.archived_at is None:
        blocking = (
            db.query(PlanningScenario)
            .join(ScenarioAllocation, ScenarioAllocation.scenario_id == PlanningScenario.id)
            .filter(
                ScenarioAllocation.backlog_item_id == item_id,
                PlanningScenario.status == "approved",
            )
            .distinct()
            .all()
        )
        if blocking:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": (
                        "Initiative is allocated to an approved scenario — "
                        "remove the allocation first."
                    ),
                    "blocking_scenarios": [
                        {"id": s.id, "name": s.name} for s in blocking
                    ],
                },
            )
        item.archived_at = datetime.utcnow()
        # Убрать из черновиков сразу — иначе элемент остаётся доступным
        # для включения в план до следующего пересчёта маппинга.
        # Утверждённые сценарии уже отсеяны проверкой выше (HTTP 422).
        draft_ids = [
            sid
            for (sid,) in db.query(PlanningScenario.id)
            .filter(PlanningScenario.status == "draft")
            .all()
        ]
        if draft_ids:
            db.query(ScenarioAllocation).filter(
                ScenarioAllocation.backlog_item_id == item_id,
                ScenarioAllocation.scenario_id.in_(draft_ids),
            ).delete(synchronize_session=False)
        db.commit()
        event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog", "planning"]})
        db.refresh(item)
    return _item_response(db, item)


class PlanningModeRequest(BaseModel):
    mode: str  # 'whole' | 'by_epics'


class IncludedRequest(BaseModel):
    included: bool


class ProjectPeriodRequest(BaseModel):
    team: str = Field(min_length=1, max_length=200)
    year: int = Field(ge=2000, le=2099, strict=True)
    quarter: int = Field(ge=1, le=4, strict=True)


class ProjectGroupsRequest(ProjectPeriodRequest):
    subgroup_ids: list[str]
    previous: list[str]


@router.put("/project-groups/{key}")
def set_project_groups(
    key: str, payload: ProjectGroupsRequest, db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus), current_user=Depends(get_current_user),
):
    """Группы общие для черновиков квартала, состав утверждения хранится в снимке."""
    from app.models.base import generate_uuid
    from app.models.team_estimate import TeamEstimate
    from app.services.subgroup_shares import team_subgroups

    team = payload.team
    if current_user.role == "manager" and current_user.default_team != team:
        raise HTTPException(403, "Нет доступа к планированию этой команды")
    begin_plan_change(db)
    project = db.query(Issue).filter_by(key=key).populate_existing().with_for_update().one_or_none()
    period = (payload.year, payload.quarter)
    setting = project_for_edit(db, project, team, period)
    valid = dict(team_subgroups(db, team))
    chosen = set(payload.subgroup_ids)
    if not valid or not chosen.issubset(valid) or len(chosen) != len(payload.subgroup_ids):
        raise HTTPException(422, "Выберите разные группы своей команды")
    old = project_groups(db, team, [project], period)[project.id]
    if sorted(old) != sorted(payload.previous):
        raise HTTPException(409, "Группы проекта уже изменены. Проверьте новый состав")
    setting.subgroup_ids = [gid for gid in valid if gid in chosen]
    db.add(setting)
    if chosen != set(old):
        # Общую оценку сохраняем. Старые доли не должны вернуться, даже
        # если позже команда выберет ровно тот же состав.
        estimates = team_estimates.period(db, team, *period).filter(
            TeamEstimate.project_id == project.id,
            or_(TeamEstimate.scope == "base", TeamEstimate.scope.like("draft:%")),
        )
        for row in estimates:
            if "subgroup_hours" in row.hours:
                row.hours = {k: v for k, v in row.hours.items() if k != "subgroup_hours"}
                row.version = generate_uuid()
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": [
        "backlog", "planning", "projects", "resource_planning", "analytics",
    ]})
    return {"subgroup_ids": setting.subgroup_ids}


class ProjectPersonRequest(ProjectPeriodRequest):
    field: Literal["assignee_employee_id", "developer_employee_id", "customer"]
    value: str | None = Field(max_length=500)
    previous: str | None


@router.patch("/projects/{key}/people")
def update_project_person(
    key: str, payload: ProjectPersonRequest, db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus), current_user=Depends(get_current_user),
):
    """Назначение в проекте выбранной команды, в том числе до появления этапов."""
    if current_user.role == "manager" and current_user.default_team != payload.team:
        raise HTTPException(403, "Нет доступа к планированию этой команды")
    begin_plan_change(db)
    project = db.query(Issue).filter_by(key=key).populate_existing().with_for_update().one_or_none()
    if not project or not db.query(BacklogItem.id).filter_by(issue_id=project.id, archived_at=None).first():
        raise HTTPException(409, "Проект недоступен в бэклоге")
    set_project_person(db, project, payload.team, (payload.year, payload.quarter),
                       payload.field, payload.value, payload.previous)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog", "planning", "resource_planning"]})
    return {"ok": True}


class ProjectPriorityRequest(ProjectPeriodRequest):
    priority: int | None = Field(ge=1, le=10, strict=True)
    previous: int | None


@router.patch("/projects/{key}/priority")
def set_project_priority(
    key: str, payload: ProjectPriorityRequest, db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus), current_user=Depends(get_current_user),
):
    """Приоритет проекта команды на квартал. Участие в плане и очередь черновика не меняем."""
    team = payload.team
    if current_user.role == "manager" and current_user.default_team != team:
        raise HTTPException(403, "Нет доступа к планированию этой команды")
    begin_plan_change(db)
    project = db.query(Issue).filter_by(key=key).populate_existing().with_for_update().one_or_none()
    setting = project_for_edit(db, project, team, (payload.year, payload.quarter))
    if setting.priority != payload.previous:
        raise HTTPException(409, "Приоритет уже изменён. Проверьте новое значение")
    setting.priority = payload.priority
    db.add(setting)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": [
        "backlog", "planning", "projects", "resource_planning",
    ]})
    return {"priority": payload.priority}


class ProjectIncludedRequest(IncludedRequest):
    team: str = Field(min_length=1, max_length=200)


@router.patch("/projects/{key}/included")
def set_project_included(
    key: str, payload: ProjectIncludedRequest, db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus), current_user=Depends(get_current_user),
):
    """Вернуть в подбор или снять отметки только в черновиках этой команды."""
    team = payload.team
    if current_user.role.value == "manager" and current_user.default_team != team:
        raise HTTPException(403, "Нет доступа к планированию этой команды")
    begin_plan_change(db)
    drafts = db.query(PlanningScenario).filter_by(
        status="draft", team=team).order_by(PlanningScenario.id).with_for_update().all()
    project = db.query(Issue).filter_by(key=key).with_for_update().one_or_none()
    if not project or not _initiative(project) or not _participates(project, team):
        raise HTTPException(409, "Команда не участвует в проекте")
    item = db.query(BacklogItem).filter_by(issue_id=project.id, archived_at=None).one_or_none()
    if not item:
        raise HTTPException(409, "Проект недоступен в бэклоге")
    choice = db.get(TeamProjectPlanning, (team, project.id))
    if choice is None:
        choice = TeamProjectPlanning(team=team, project_id=project.id)
        db.add(choice)
    choice.included = payload.included
    try:
        if not payload.included:
            for draft in drafts:
                uncheck_projects(db, draft, {project.id})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Другой сотрудник изменил участие команды. Обновите список")
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog", "planning", "resource_planning"]})
    return {"included": payload.included}


def _reconcile_mode(db: Session, item_id: str) -> None:
    """Синхронизировать draft-allocations элемента с режимом и галочкой «В план».

    RFA-родитель «по эпикам» (контекст) или задача со снятой галочкой — снять
    её allocations из черновиков (утверждённые не трогаем); иначе — добить
    (идемпотентно). Выравнивает существующие сценарии сразу, не дожидаясь
    self-heal при следующем открытии.
    """
    svc = BacklogService(db)
    bi = db.get(BacklogItem, item_id)
    if item_id in mode_excluded_backlog_ids(db) or (bi is not None and not bi.included_in_planning):
        svc._remove_draft_allocations(item_id)
    else:
        svc._ensure_draft_allocations(item_id)


@router.patch("/{item_id}/planning-mode")
def set_planning_mode(
    item_id: str,
    payload: PlanningModeRequest,
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Переключить режим планирования RFA: whole (целиком) или by_epics (по эпикам).

    При переходе в «по эпикам» сам RFA-родитель по умолчанию становится
    контекстом (исчезает из сценариев) — в план идут дочерние Эпики. Вернуть
    родителя можно галочкой «Включить саму RFA» (для непокрытых кварталов).
    """
    if payload.mode not in ("whole", "by_epics"):
        raise HTTPException(422, "mode must be 'whole' or 'by_epics'")

    def work() -> dict:
        bi = db.query(BacklogItem).filter_by(id=item_id).one_or_none()
        if bi is None:
            raise HTTPException(404, "BacklogItem not found")
        if bi.issue and _initiative(bi.issue):
            raise HTTPException(409, "Планирование проекта настраивается отдельно для каждой команды")
        if (
            payload.mode == "whole"
            and multi_team_lock_enabled(db)
            and issue_is_multi_team(bi.issue)
        ):
            raise HTTPException(
                409,
                "Мультикомандную RFA нельзя планировать целиком — только по Эпикам",
            )
        bi.planning_mode = payload.mode
        # by_epics → родитель по умолчанию контекст; whole → флаг участия не нужен.
        bi.included_in_planning = payload.mode != "by_epics"
        db.flush()
        _reconcile_mode(db, item_id)
        result_mode = bi.planning_mode
        result_included = bi.included_in_planning
        db.commit()
        return {"id": item_id, "planning_mode": result_mode, "included_in_planning": result_included}

    # Выравнивание черновиков перебирает весь бэклог — в пуле потоков.
    result = work()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog", "planning"]})
    return result


@router.patch("/{item_id}/included")
def set_included(
    item_id: str,
    payload: IncludedRequest,
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Галочка «В план» для любой задачи бэклога.

    Выключили — задача не кандидат, её распределения уходят из черновых
    сценариев (утверждённые не трогаем). Включили — добавляется в черновики
    своей команды. Для RFA «по эпикам» это та же галочка «Включить саму RFA».
    Мультикомандную RFA с детьми включить целиком нельзя — только по Эпикам.
    """
    def work() -> dict:
        bi = db.query(BacklogItem).filter_by(id=item_id).one_or_none()
        if bi is None:
            raise HTTPException(404, "BacklogItem not found")
        if bi.issue and _initiative(bi.issue):
            raise HTTPException(409, "Выберите команду и измените участие проекта в её бэклоге")
        if payload.included and bi.id in _include_locked_ids([bi], multi_team_lock_enabled(db)):
            raise HTTPException(
                409,
                "Мультикомандную RFA нельзя включить в сценарий — планируйте по Эпикам",
            )
        bi.included_in_planning = payload.included
        db.flush()
        _reconcile_mode(db, item_id)
        result_included = bi.included_in_planning
        db.commit()
        return {"id": item_id, "included_in_planning": result_included}

    # Выравнивание черновиков перебирает весь бэклог — в пуле потоков.
    result = work()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog", "planning"]})
    return result


@router.post("/{item_id}/restore", response_model=BacklogItemResponse)
def restore_backlog_item(
    item_id: str,
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Восстановить инициативу из архива в активный бэклог.

    Если инициатива привязана к Jira-задаче, а в Jira категория сейчас
    архивная — 409: Jira source-of-truth, сначала смените категорию там.
    Идемпотентно: уже активный элемент — no-op.
    """
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == item_id)
        .first()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Backlog item not found")

    if item.archived_at is not None:
        if item.issue is not None and item.issue.category not in TRACKED_CATEGORIES and not stage_parent(item.issue):
            raise HTTPException(
                status_code=409,
                detail=(
                    "В Jira у задачи архивная категория — сначала смените категорию "
                    "в Jira на вкладке «Категории задач»."
                ),
            )
        if item.issue is not None and (is_cancel_like(item.issue) or item.issue.status_category == "done"):
            raise HTTPException(
                status_code=409,
                detail=(
                    "В Jira задача завершена или отменена — сначала "
                    "переведите её в активный статус."
                ),
            )
        item.archived_at = None
        db.commit()
        event_bus.publish_nowait({"type": "entity_changed", "entities": ["backlog"]})
        db.refresh(item)
    return _item_response(db, item)

@router.get("/preview/facts")
def preview_facts(team: str, year: int = Query(ge=2000, le=2098), quarter: int = Query(ge=1,le=4), db: Session = Depends(get_db)):
    from datetime import date,timedelta
    from app.services.plan_common import subtree_ids,chunked
    from app.services.team_membership import member_intervals,day_in_intervals
    from app.models import Worklog,Issue
    start=date(year,3*quarter-2,1)
    end=date(year+quarter//4,quarter%4*3+1,1)
    periods=member_intervals(db,[team],start,end-timedelta(days=1))
    keys=dict(db.query(Issue.id,Issue.key).filter(Issue.team==team,Issue.issue_type.in_(EPICS)).all())
    from app.services.stage_rules import project_only
    trees=project_only(db,subtree_ids(db,list(keys)))
    owners={child:keys[root] for root,children in trees.items() for child in children}
    result={}
    for ids in chunked(list(owners)):
        for iid,emp,when,hours in db.query(Worklog.issue_id,Worklog.employee_id,Worklog.started_at,Worklog.hours).filter(Worklog.issue_id.in_(ids),Worklog.started_at>=start,Worklog.started_at<end):
            amounts=result.setdefault(owners[iid],[0,0])
            amounts[0 if day_in_intervals(when.date(),periods.get(emp,[])) else 1]+=hours or 0
    return result
