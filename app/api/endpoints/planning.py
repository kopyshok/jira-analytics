"""Planning scenarios API endpoints.

CRUD сценариев квартального планирования.

Flow:
1. PM создаёт сценарий: `POST /scenarios` с `{name, year, quarter}` →
   создаётся draft, в allocations кладутся доступные строки бэклога
   c `included_flag=False, planned_hours=0`.
2. PM отмечает нужные задачи: `PATCH /scenarios/{id}/allocations/{alloc_id}`
   с `{included: true|false}`. Сервер сам подставляет
   `planned_hours = backlog_item.estimate_hours` при включении, сбрасывает
   в 0 при выключении.
3. Утверждение: `POST /scenarios/{id}/approve` → status='approved'.
   Откат: `POST /scenarios/{id}/revert-to-draft` → status='draft'.

Утверждённые сценарии редактировать нельзя (409) — сначала revert.
"""

import calendar
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import String, and_, func, or_
from sqlalchemy.orm import Session, joinedload

from app.core.auth_deps import get_current_user
from app.database import get_db
from app.models import (
    Absence,
    AbsenceReason,
    AppSetting,
    BacklogItem,
    Employee,
    Issue,
    PlanningScenario,
    RoleCapacityRule,
    ScenarioAbsenceSnapshot,
    ScenarioAllocation,
    ScenarioAllocationSnapshot,
    ScenarioCapacitySnapshot,
    ScenarioRevision,
    ScenarioRevisionItem,
    ScenarioRule,
    ScenarioTeamSnapshot,
)
from app.schemas.capacity_diff import (
    AbsenceChange,
    CapacityDiffResponse,
    EmployeeDiff,
    MonthDiff,
)
from app.schemas.assignee_candidates import CandidateGroupOut
from app.schemas.multi_team_progress import MultiTeamProgressOut
from app.schemas.scenario_override import AllocationOverrideRequest
from app.services import opo_policy, team_membership
from app.services import subgroup_shares as ss
from app.models.team_estimate import TeamEstimate
from app.services.project_groups import estimate_split
from app.services.team_estimates import scenario_estimates
from app.services.capacity_service import CapacityService
from app.services.allocation_estimates import effective_estimate_hours
from app.services.continuation_service import ContinuationService
from app.services.resource_base_service import ResourceBaseService
from app.services.snapshot_writer import SnapshotWriter
from app.services.event_bus import EventBroadcaster, get_event_bus
from app.services.finance_fields import finance_values
from app.services import quarter_results
from app.services.backlog_service import (
    descendant_backlog_ids_of_included_ancestors,
    issue_is_multi_team,
    project_rows,
)
from app.services.multi_team_progress import multi_team_progress, row_progress
from app.services.assignee_candidates import candidate_groups, jira_assignee_id
from app.services.cross_team_occupancy import quarter_num
from app.services.jira_developer import jira_developers_for_items
from app.services.plan_common import quarter_bounds
from app.services.subgroup_flow_service import flow_for_team
from app.services.planning_candidates import apply_exclusions, begin_plan_change, candidates, new_allocation
from app.services.backlog_service import approved_conflict_ids


router = APIRouter()

QUARTER_MONTHS = {1: (1, 2, 3), 2: (4, 5, 6), 3: (7, 8, 9), 4: (10, 11, 12)}


class ContinuationInfoRow(BaseModel):
    spent: Dict[str, float]
    spent_total: float
    is_continuation: bool
    jira_estimate: Dict[str, float]


class ContinuationInfoResponse(BaseModel):
    info_by_allocation_id: Dict[str, ContinuationInfoRow]


def _resolve_absence_hours(absence: Absence, capacity_svc: CapacityService) -> float:
    """Часы отсутствия: явное значение либо расчёт по производственному календарю."""
    if absence.hours_total is not None:
        return float(absence.hours_total)
    return capacity_svc._norm_hours_in_range(absence.start_date, absence.end_date)


# === Schemas ===

class ScenarioCreate(BaseModel):
    name: str
    year: int
    quarter: int = Field(ge=1, le=4)
    team: Optional[str] = None
    external_qa_hours: Optional[float] = None


class ScenarioUpdate(BaseModel):
    name: Optional[str] = None
    team: Optional[str] = None
    external_qa_hours: Optional[float] = None


class ApproveBody(BaseModel):
    note: Optional[str] = None
    result_versions: dict[str, str | None] | None = None


class CapacitySnapshotOut(BaseModel):
    employee_id: Optional[str]
    employee_name: str
    year: int
    month: int
    norm_hours: float
    available_hours: float
    backlog_pool_hours: Optional[float] = None

    class Config:
        from_attributes = True


class RevisionItemOut(BaseModel):
    backlog_item_id: Optional[str]
    backlog_item_name: str
    action: str

    class Config:
        from_attributes = True


class RevisionOut(BaseModel):
    id: str
    revision_number: int
    approved_at: str
    note: Optional[str]
    items: List[RevisionItemOut]
    capacity_snapshots: List[CapacitySnapshotOut]

    class Config:
        from_attributes = True


class RevisionDiffItem(BaseModel):
    backlog_item_id: Optional[str]
    backlog_item_name: str


class RevisionDiffMonth(BaseModel):
    year: int
    month: int
    r1_norm_hours: float
    r1_available_hours: float
    r2_norm_hours: float
    r2_available_hours: float
    delta_norm_hours: float
    delta_available_hours: float


class RevisionDiffEmployee(BaseModel):
    employee_id: Optional[str]
    employee_name: str
    months: List[RevisionDiffMonth]
    delta_total_norm_hours: float
    delta_total_available_hours: float


class RevisionDiffSide(BaseModel):
    revision_number: int
    approved_at: str
    note: Optional[str]
    included_count: int


class RevisionDiffResponse(BaseModel):
    r1: RevisionDiffSide
    r2: RevisionDiffSide
    added: List[RevisionDiffItem]
    removed: List[RevisionDiffItem]
    kept: List[RevisionDiffItem]
    capacity: List[RevisionDiffEmployee]


class ScenarioResponse(BaseModel):
    id: str
    name: str
    quarter: Optional[str] = None
    year: Optional[int] = None
    status: str
    team: Optional[str] = None
    external_qa_hours: Optional[float] = None
    estimate_count: Optional[int] = None

    class Config:
        from_attributes = True


class ScenarioRuleOut(BaseModel):
    id: str
    role: Optional[str] = None
    work_type_id: str
    percent_of_norm: float

    class Config:
        from_attributes = True


class ScenarioRuleInput(BaseModel):
    role: Optional[str] = None
    work_type_id: str
    percent_of_norm: float


class ScenarioRulesReplaceBody(BaseModel):
    rules: List[ScenarioRuleInput]


class AllocationPatch(BaseModel):
    # Метка вкладки нужна только для исключения собственного уведомления.
    tab_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    included: Optional[bool] = None
    planned_hours: Optional[float] = Field(default=None, ge=0)
    # Поднимать ли включённую задачу в начало списка. Личная настройка
    # пользователя — кто её выключил, у того строка остаётся на месте.
    lift: bool = True


class AllocationResponse(BaseModel):
    """Allocation + денормализованные поля BacklogItem для рендера таблицы."""

    id: str
    scenario_id: str
    backlog_item_id: str
    included: bool
    planned_hours: Optional[float] = None

    # Denormalised BacklogItem fields.
    title: str
    jira_key: Optional[str] = None
    priority: Optional[int] = None
    people_source_key: Optional[str] = None
    project_priority: bool = False
    # Часы этапа заданы оценкой проекта командой: whole — общая, stages — по этапам.
    project_estimate: Optional[str] = None
    estimate_hours: Optional[float] = None
    estimate_analyst_hours: Optional[float] = None
    estimate_dev_hours: Optional[float] = None
    estimate_qa_hours: Optional[float] = None
    estimate_opo_hours: Optional[float] = None
    override_estimate_analyst_hours: Optional[float] = None
    override_estimate_dev_hours: Optional[float] = None
    override_estimate_qa_hours: Optional[float] = None
    override_estimate_opo_hours: Optional[float] = None
    opo_analyst_ratio: Optional[float] = None
    impact: Optional[str] = None
    risk: Optional[str] = None
    assignee_employee_id: Optional[str] = None
    assignee_display_name: Optional[str] = None
    assignee_role: Optional[str] = None
    # Разработчик строки — только ручной выбор (Jira не пишет).
    developer_employee_id: Optional[str] = None
    developer_display_name: Optional[str] = None
    customer: Optional[str] = None
    cost_type: Optional[str] = None
    # Финансовые поля карточки из Jira: только заполненные, ключ — имя поля.
    finance: dict[str, float] = {}
    source_category: Optional[str] = None
    status: Optional[str] = None
    status_category: Optional[str] = None
    issue_id: Optional[str] = None
    has_children_in_backlog: bool = False
    # Группа внутри команды. None — команда без деления либо группа не определена.
    subgroup_id: Optional[str] = None
    subgroup_ids: list[str] | None = None
    subgroup_hours: dict[str, dict[str, float]] = {}
    # Эпик мультикомандной RFA: сколько команд RFA уже взяли работу. Только в списке.
    multi_team_progress: Optional[MultiTeamProgressOut] = None


class AllocationPersonPatch(BaseModel):
    people_source_key: str | None = None
    previous: str | None = None


class AllocationAssigneePatch(AllocationPersonPatch):
    assignee_employee_id: str | None


class AllocationDeveloperPatch(AllocationPersonPatch):
    developer_employee_id: str | None


class AllocationCustomerPatch(AllocationPersonPatch):
    customer: str | None = Field(max_length=500)


class AllocationPriorityPatch(BaseModel):
    priority: int | None = Field(ge=1, le=10, strict=True)
    previous: int | None


class AllocationsReorderBody(BaseModel):
    """Список allocation.id в желаемом порядке (от верха к низу)."""

    ordered_ids: List[str]


# === Resource base schemas ===

class ResourceBaseDayOut(BaseModel):
    date: str  # ISO "YYYY-MM-DD"
    hours: float


class ResourceBaseEmployeeOut(BaseModel):
    employee_id: str
    display_name: str
    role: Optional[str] = None
    total_hours: float
    # Норма до вычета обязательных работ (после отсутствий) — для подписи
    # «норма» на фронте; личный процент обязательных работ у человека может
    # отличаться от среднего по роли.
    gross_hours: float = 0.0
    days: List[ResourceBaseDayOut]
    # Общий сотрудник: ресурс не делится, но пересечение команд показывается.
    shared_with: List[str] = []
    committed_hours_all_teams: float = 0.0
    is_overcommitted: bool = False
    subgroup_id: Optional[str] = None
    # Часы по группам (ключ "" — дни без группы) и подписи участия в группе
    # за квартал («60%», «с 15.11»). Пусто — у команды нет деления.
    subgroup_hours: Dict[str, float] = {}
    subgroup_labels: Dict[str, str] = {}


class ResourceBaseOut(BaseModel):
    year: int
    quarter: int
    team: str
    employees: List[ResourceBaseEmployeeOut]
    role_totals: Dict[str, float]
    external_qa_hours: Optional[float] = None
    qa_counted: bool = True


class WorkTypeRowOut(BaseModel):
    work_type_id: str
    work_type_label: str
    by_role: Dict[str, float]
    by_role_pct: Dict[str, Optional[float]]
    total: float
    subtracts_from_pool: bool


class ResourceSummaryOut(BaseModel):
    year: int
    quarter: int
    team: str
    roles: List[str]
    role_employee_names: Dict[str, List[str]]
    total_by_role: Dict[str, float]
    total: float
    work_type_rows: List[WorkTypeRowOut]
    available_for_backlog_by_role: Dict[str, float]
    available_for_backlog_total: float
    external_qa_hours: Optional[float] = None
    calendar_gross_by_role: Dict[str, float] = {}
    absence_days_by_employee: List[Dict] = []
    # Разрез по группам внутри команды; пусто — признак деления выключен.
    subgroups: List[Dict] = []
    gross_by_subgroup_role: Dict[str, Dict[str, float]] = {}
    available_by_subgroup_role: Dict[str, Dict[str, float]] = {}
    # Переток внутри команды за квартал: сколько часов группы ушло к соседям
    # и сколько пришло от них. Это расход ёмкости, а не помощь извне.
    flow_by_subgroup: List[Dict] = []
    # Часы команды, забронированные планами других команд, где люди тоже
    # состоят (уже вычтены из «На бэклог»).
    booked_by_other_teams_by_role: Dict[str, float] = {}
    # Часы команды в планах команд, взявших её людей к себе (не вычтены).
    borrowed_by_other_teams_by_role: Dict[str, float] = {}
    # Нормированные работы основной команды у общих сотрудников, для которых
    # команда сценария не основная (вычтены из «На бэклог»), и кому сколько.
    primary_normed_by_role: Dict[str, float] = {}
    primary_normed_people: List[Dict] = []
    # Активные сотрудники без группы хоть в один день участия в квартале:
    # [{employee_id, display_name}]. Пока список не пуст, утвердить нельзя.
    ungrouped_employees: List[Dict] = []
    # Выключатель команды «Тестировщики в сценариях»; False — их в сводке нет.
    qa_counted: bool = True


# === Helpers ===

def _to_scenario_resp(s: PlanningScenario) -> ScenarioResponse:
    return ScenarioResponse(
        id=s.id,
        name=s.name,
        quarter=s.quarter,
        year=s.year,
        status=s.status,
        team=s.team,
        external_qa_hours=s.external_qa_hours,
    )


def _scenario_bounds(scenario: PlanningScenario) -> Optional[tuple[date, date]]:
    """Первый и последний день квартала сценария. None — год/квартал не заданы."""
    q = quarter_num(scenario.quarter)
    if not (scenario.year and q):
        return None
    return quarter_bounds(scenario.year, q)


def _subgroup_by_employee(db: Session, scenario: PlanningScenario) -> dict:
    """Группа сотрудника на опорный день квартала — для идей без задачи.

    Опорный день — сегодня, прижатый к границам квартала сценария. Поделённый
    между группами группы не получает: его идея остаётся «Без группы».
    Пусто — у команды нет деления.
    """
    team = scenario.team
    if not team or not ss.team_subgroups(db, team):
        return {}
    bounds = _scenario_bounds(scenario)
    today = date.today()
    day = today if bounds is None else min(max(today, bounds[0]), bounds[1])
    out = {}
    for emp_id, records in ss.load_team(db, team).items():
        group = ss.single_group_on(records, day)
        if group:
            out[emp_id] = group
    return out


from app.services.project_stages import EPICS, project_period, team_priorities, _initiative, _participates
from app.services.project_people import (
    ApprovedProject, apply_people, approved_projects, jira_source, people_for, project_for_edit,
    set_project_person, team_sources, validate_people,
)

def _to_allocation_resp(
    alloc: ScenarioAllocation,
    item: BacklogItem,
    employee_role_by_name: dict | None = None,
    parents_in_backlog: set | None = None,
    subgroup_by_employee: dict | None = None,
    multi_team_progress: Optional[MultiTeamProgressOut] = None,
    ranks: dict | None = None,
    sources: dict | None = None,
    approved: ApprovedProject | None = None,
    estimate: TeamEstimate | None = None,
) -> AllocationResponse:
    people = approved.people if approved else people_for(item, sources or {}, employee_role_by_name)
    has_children = bool(
        parents_in_backlog and item.issue_id and item.issue_id in parents_in_backlog
    )
    # Группа берётся из материализованного поля задачи — там уже отработала
    # лесенка резолвера. Идея без задачи опирается на группу исполнителя.
    subgroup_id = people.subgroup_id
    if people.subgroup_ids is None and not subgroup_id and subgroup_by_employee and people.assignee_employee_id:
        subgroup_id = subgroup_by_employee.get(people.assignee_employee_id)
    # У неотмеченных проектов прежних черновиков ещё нет квартальных полей.
    # Общие часы Jira не должны появляться в строке сценария.
    project = bool(item.issue and _initiative(item.issue))
    original = not project or alloc.included_flag
    return AllocationResponse(
        id=alloc.id,
        scenario_id=alloc.scenario_id,
        backlog_item_id=alloc.backlog_item_id,
        included=bool(alloc.included_flag),
        planned_hours=alloc.planned_hours,
        title=item.title,
        jira_key=item.issue.key if item.issue else None,
        priority=approved.priority if approved else (ranks or {}).get(item.issue_id, item.priority),
        project_priority=project,
        estimate_hours=item.estimate_hours if original else None,
        estimate_analyst_hours=item.estimate_analyst_hours if original else None,
        estimate_dev_hours=item.estimate_dev_hours if original else None,
        estimate_qa_hours=item.estimate_qa_hours if original else None,
        estimate_opo_hours=item.estimate_opo_hours if original else None,
        override_estimate_analyst_hours=alloc.override_estimate_analyst_hours,
        override_estimate_dev_hours=alloc.override_estimate_dev_hours,
        override_estimate_qa_hours=alloc.override_estimate_qa_hours,
        override_estimate_opo_hours=alloc.override_estimate_opo_hours,
        opo_analyst_ratio=item.opo_analyst_ratio,
        impact=item.impact,
        risk=item.risk,
        assignee_employee_id=people.assignee_employee_id,
        assignee_display_name=people.assignee_display_name,
        assignee_role=people.assignee_role,
        developer_employee_id=people.developer_employee_id,
        developer_display_name=people.developer_display_name,
        customer=people.customer,
        people_source_key=people.people_source_key,
        cost_type=item.cost_type,
        finance=finance_values(item.issue),
        source_category=item.issue.category if item.issue else None,
        status=item.issue.status if item.issue else None,
        status_category=item.issue.status_category if item.issue else None,
        issue_id=item.issue_id,
        has_children_in_backlog=has_children,
        subgroup_id=subgroup_id,
        subgroup_ids=people.subgroup_ids,
        subgroup_hours=people.subgroup_hours if approved else estimate_split(estimate, people.subgroup_ids),
        multi_team_progress=multi_team_progress,
    )


def _resource_to_response(base) -> ResourceBaseOut:
    return ResourceBaseOut(
        year=base.year,
        quarter=base.quarter,
        team=base.team,
        employees=[
            ResourceBaseEmployeeOut(
                employee_id=e.employee_id,
                display_name=e.display_name,
                role=e.role,
                total_hours=e.total_hours,
                gross_hours=getattr(e, "gross_hours", 0.0),
                days=[
                    ResourceBaseDayOut(date=d.date.isoformat(), hours=d.hours)
                    for d in e.days
                ],
                shared_with=list(getattr(e, "shared_with", []) or []),
                committed_hours_all_teams=getattr(e, "committed_hours_all_teams", 0.0),
                is_overcommitted=bool(getattr(e, "is_overcommitted", False)),
                subgroup_id=getattr(e, "subgroup_id", None),
                subgroup_hours=getattr(e, "subgroup_hours", {}) or {},
                subgroup_labels=getattr(e, "subgroup_labels", {}) or {},
            )
            for e in base.employees
        ],
        role_totals=base.role_totals,
        external_qa_hours=base.external_qa_hours,
        qa_counted=getattr(base, "qa_counted", True),
    )


def _require_draft(scenario: Optional[PlanningScenario]) -> None:
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    if scenario.status != "draft":
        raise HTTPException(
            status_code=409,
            detail=(
                "Scenario is approved; revert to draft before editing"
            ),
        )


@router.get("/opo-cutoff")
def get_opo_cutoff(db: Session = Depends(get_db)) -> dict:
    """Отсечка ОПЭ для любого пользователя: `/settings` — только для админа,
    а экраны планирования должны знать, выключен ли ОПЭ в квартале."""
    row = db.query(AppSetting).filter(AppSetting.key == opo_policy.SETTING_KEY).one_or_none()
    return {"key": opo_policy.SETTING_KEY, "value": row.value if row else None}


# === Scenarios CRUD ===

@router.get("/scenarios", response_model=List[ScenarioResponse])
def list_scenarios(
    year: Optional[int] = Query(None),
    quarter: Optional[int] = Query(None, ge=1, le=4),
    status: Optional[str] = Query(None, pattern="^(draft|approved)$"),
    teams: Optional[str] = Query(None, description="Comma-separated team codes to filter by"),
    db: Session = Depends(get_db),
):
    """Список сценариев планирования (опционально по году/кварталу/статусу)."""
    query = db.query(PlanningScenario)
    if year is not None:
        query = query.filter(PlanningScenario.year == year)
    if quarter is not None:
        query = query.filter(PlanningScenario.quarter == f"Q{quarter}")
    if status is not None:
        query = query.filter(PlanningScenario.status == status)
    teams_list = [t.strip() for t in (teams or "").split(",") if t.strip()]
    if teams_list:
        query = query.filter(PlanningScenario.team.in_(teams_list))
    from app.models.team_estimate import TeamEstimate
    estimates = db.query(func.count(TeamEstimate.id)).filter(
        TeamEstimate.scope == "draft:" + PlanningScenario.id,
        TeamEstimate.team == PlanningScenario.team,
        TeamEstimate.year == PlanningScenario.year,
        "Q" + TeamEstimate.quarter.cast(String) == PlanningScenario.quarter,
    )
    rows = query.add_columns(estimates.scalar_subquery()).order_by(
        PlanningScenario.year.desc(),
        PlanningScenario.quarter,
        PlanningScenario.name,
        PlanningScenario.created_at,
        PlanningScenario.id,
    ).all()
    result = []
    for scenario, count in rows:
        row = _to_scenario_resp(scenario)
        if scenario.status == "draft":
            row.estimate_count = count
        result.append(row)
    return result


def _append_candidates(db, scenario, items, offset=0):

    ranks = team_priorities(db, [i.issue_id for i in items if i.issue_id], scenario.team, project_period(scenario))
    estimates = scenario_estimates(db, scenario)
    items.sort(key=lambda i: (ranks.get(i.issue_id, i.priority) or 999, i.title or ""))
    for index, item in enumerate(items, 1):
        db.add(new_allocation(scenario, item, estimates, offset + index))


@router.post("/scenarios", response_model=ScenarioResponse, status_code=201)
def create_scenario(
    data: ScenarioCreate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Создать draft-сценарий. В allocations кладутся доступные строки бэклога
    c ``included_flag=False, planned_hours=0`` — PM отмечает нужные галочками.
    """
    quarter_results.require_team(user, data.team)
    scenario = PlanningScenario(
        name=data.name,
        year=data.year,
        quarter=f"Q{data.quarter}",
        status="draft",
        team=data.team,
        external_qa_hours=data.external_qa_hours,
    )
    db.add(scenario)
    db.flush()

    items = candidates(db, scenario)
    _append_candidates(db, scenario, items)

    # Копировать правила из role_capacity_rules для указанного квартала.
    template_rules = (
        db.query(RoleCapacityRule)
        .filter(
            RoleCapacityRule.year == data.year,
            RoleCapacityRule.quarter == data.quarter,
        )
        .all()
    )
    for rcr in template_rules:
        db.add(
            ScenarioRule(
                scenario_id=scenario.id,
                role=rcr.role,
                work_type_id=rcr.work_type_id,
                percent_of_norm=rcr.percent_of_norm,
            )
        )

    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning"]})
    db.refresh(scenario)
    return _to_scenario_resp(scenario)


@router.get("/scenarios/{scenario_id}/results")
def scenario_results(
    scenario_id: str, db: Session = Depends(get_db), user=Depends(get_current_user),
) -> dict:
    plan = db.get(PlanningScenario, scenario_id)
    quarter_results.check_team(plan, user)
    return quarter_results.scenario_results(db, plan)


@router.put("/scenarios/{scenario_id}/results/{alloc_id}")
def set_result(
    scenario_id: str, alloc_id: str, data: quarter_results.ResultInput,
    db: Session = Depends(get_db), user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
) -> dict:
    begin_plan_change(db)
    plan = db.get(PlanningScenario, scenario_id, with_for_update=True)
    quarter_results.check_team(plan, user)
    quarter_results.save_result(db, plan, alloc_id, data)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning"]})
    return {"ok": True}


@router.post("/scenarios/{scenario_id}/approve", response_model=ScenarioResponse)
def approve_scenario(
    scenario_id: str,
    body: ApproveBody = ApproveBody(),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Зафиксировать сценарий: status='approved'.

    Создаёт запись пересмотра с диффом инициатив и снапшотом нормы команды.
    """
    # Строка сценария — под замок: два утверждения сразу (двойной клик, два
    # пользователя) дали бы два пересмотра с одним номером.
    begin_plan_change(db)
    scenario = db.get(PlanningScenario, scenario_id, with_for_update=True)
    _require_draft(scenario)
    quarter_results.check_team(scenario, user)

    # В команде с делением у каждого активного сотрудника должна быть группа
    # на все дни участия в квартале — иначе ресурс групп не сходится.
    # Проверка — до любой записи.
    bounds = _scenario_bounds(scenario)
    if scenario.team and bounds:
        missing = ss.ungrouped_members(db, scenario.team, *bounds)
        if missing:
            names = [
                n
                for (n,) in db.query(Employee.display_name)
                .filter(Employee.id.in_(missing))
                .order_by(Employee.display_name)
            ]
            raise HTTPException(
                status_code=409,
                detail="Нельзя утвердить: у сотрудников нет группы — " + ", ".join(names),
            )

    # В плане отмечается проект целиком: этапы прежней схемы сворачиваем в проект.
    # Эпик «Проектов» без инициативы не утверждается — нужна инициатива или другая категория.
    from app.services.team_estimates import fold_stages
    fold_stages(db, scenario)
    projects, _stages, orphans = project_rows(db)
    # Два черновика могут содержать одну и ту же работу до первого утверждения.
    # Проверяем занятость после блокировки задач в одинаковом порядке.
    picked = (db.query(BacklogItem.id, BacklogItem.issue_id).join(
        ScenarioAllocation, ScenarioAllocation.backlog_item_id == BacklogItem.id
    ).filter(ScenarioAllocation.scenario_id == scenario.id,
             ScenarioAllocation.included_flag.is_(True), BacklogItem.issue_id.isnot(None)).all())
    if picked:
        issues = {i.id: i for i in db.query(Issue).filter(Issue.id.in_([iid for _, iid in picked]))
                  .order_by(Issue.id).populate_existing().with_for_update()}
        project_ids = {iid for bid, iid in picked if bid in projects}
        from app.services.project_groups import check_distribution
        check_distribution(db, scenario, [issues[iid] for iid in project_ids])
        from app.services.backlog_service import is_cancel_like
        archived = {iid for iid, in db.query(BacklogItem.issue_id).filter(
            BacklogItem.issue_id.in_(project_ids), BacklogItem.archived_at.isnot(None))}
        unavailable = sorted(i.key for i in issues.values() if scenario.team and i.id in project_ids and (
                             i.id in archived or i.status_category == "done" or is_cancel_like(i)
                             or not _participates(i, scenario.team)))
        if unavailable:
            raise HTTPException(409, "Проверьте статус проекта и участие команды в Jira или снимите отметки у "
                                + ", ".join(unavailable))
        blocked = approved_conflict_ids(db, scenario.year, scenario.quarter, projects, scenario.team)
        conflicts = sorted(issues[iid].key for bid, iid in picked if bid in blocked)
        if conflicts:
            raise HTTPException(409, "Задачи уже включены в утверждённый план. Снимите отметки у "
                                + ", ".join(conflicts))
    lost = sorted(
        item.issue.key if item.issue else item.title
        for alloc, item in db.query(ScenarioAllocation, BacklogItem)
        .join(BacklogItem, ScenarioAllocation.backlog_item_id == BacklogItem.id)
        .filter(ScenarioAllocation.scenario_id == scenario_id,
                ScenarioAllocation.included_flag == True,  # noqa: E712
                BacklogItem.id.in_(orphans))
    )
    if lost:
        raise HTTPException(status_code=409, detail="Нельзя утвердить: у эпика нет инициативы — "
                            "укажите её или смените категорию: " + ", ".join(lost))

    now = datetime.utcnow()

    quarter_results.prepare_approval(db, scenario, body.result_versions)
    # --- Порядковый номер ревизии ---
    prev_count = (
        db.query(ScenarioRevision)
        .filter(ScenarioRevision.scenario_id == scenario_id)
        .count()
    )
    revision_number = prev_count + 1

    # --- Предыдущая ревизия (нужна до создания новой) ---
    prev_revision = (
        db.query(ScenarioRevision)
        .filter(
            ScenarioRevision.scenario_id == scenario_id,
            ScenarioRevision.revision_number == revision_number - 1,
        )
        .first()
    )

    # --- Создать запись ревизии ---
    revision = ScenarioRevision(
        scenario_id=scenario_id,
        revision_number=revision_number,
        approved_at=now,
        note=body.note,
        parent_revision_id=prev_revision.id if prev_revision else None,
        algo_version="v2",
    )
    db.add(revision)
    db.flush()

    # --- Дифф инициатив ---
    included_rows = (
        db.query(ScenarioAllocation, BacklogItem)
        .join(BacklogItem, ScenarioAllocation.backlog_item_id == BacklogItem.id)
        .filter(
            ScenarioAllocation.scenario_id == scenario_id,
            ScenarioAllocation.included_flag == True,  # noqa: E712
        )
        .all()
    )
    current_included: dict[str, str] = {
        alloc.backlog_item_id: item.title
        for alloc, item in included_rows
    }

    if prev_revision:
        # Ревизия хранит только изменения, поэтому прежний состав собираем по всей цепочке.
        # Deleted backlog items (backlog_item_id=NULL via SET NULL FK) are silently
        # omitted from prev_included — their exclusion won't appear in this revision's diff.
        prev_included: dict[str, str] = {
            key: name
            for key, name in _state_at_revision(scenario_id, prev_revision.revision_number, db).items()
            if not key.startswith("__deleted__")
        }
        added = {k: v for k, v in current_included.items() if k not in prev_included}
        removed = {k: v for k, v in prev_included.items() if k not in current_included}
    else:
        added = current_included
        removed = {}

    for item_id, item_name in added.items():
        db.add(ScenarioRevisionItem(
            revision_id=revision.id,
            backlog_item_id=item_id,
            backlog_item_name=item_name,
            action="included",
        ))
    for item_id, item_name in removed.items():
        db.add(ScenarioRevisionItem(
            revision_id=revision.id,
            backlog_item_id=item_id,
            backlog_item_name=item_name,
            action="excluded",
        ))

    # Оценки проектов — в строки до снимков: в историю попадают учтённые часы.
    from app.services.team_estimates import apply as apply_project_estimates
    if apply_project_estimates(db, scenario, fill_missing=True):
        db.flush()

    # --- Снапшоты ревизии (v2) ---
    writer = SnapshotWriter(db)
    writer.write_team_snapshot(revision, scenario)
    writer.write_calendar_snapshot(revision, scenario)
    writer.write_rules_snapshot(revision, scenario)
    writer.write_dictionary_snapshot(revision)
    writer.write_capacity_snapshot(revision, scenario)
    writer.write_norm_snapshot(revision, scenario)
    writer.write_allocation_snapshot(revision, scenario)
    writer.write_allocation_breakdown(revision, scenario)

    # --- Снапшот отсутствий команды (inline, будет перенесён в SnapshotWriter позже) ---
    if scenario.team and scenario.year and scenario.quarter:
        q = int(str(scenario.quarter).replace("Q", ""))
        months = QUARTER_MONTHS[q]
        quarter_start = date(scenario.year, months[0], 1)
        last_day = calendar.monthrange(scenario.year, months[-1])[1]
        quarter_end = date(scenario.year, months[-1], last_day)
        emp_ids = list(
            team_membership.members_overlapping(
                db, [scenario.team], quarter_start, quarter_end
            )
        )
        employees = (
            db.query(Employee)
            .filter(Employee.id.in_(emp_ids), Employee.is_active == True)  # noqa: E712
            .all()
        )
        capacity_svc = CapacityService(db)

        absences = (
            db.query(Absence)
            .filter(
                Absence.employee_id.in_([emp.id for emp in employees]),
                Absence.start_date <= quarter_end,
                Absence.end_date >= quarter_start,
            )
            .all()
        )

        reason_ids = list({a.reason_id for a in absences if a.reason_id})
        reasons: dict[str, str] = {}
        if reason_ids:
            reasons = {
                r.id: r.label
                for r in db.query(AbsenceReason).filter(AbsenceReason.id.in_(reason_ids)).all()
            }
        emp_names = {emp.id: emp.display_name for emp in employees}

        for ab in absences:
            db.add(ScenarioAbsenceSnapshot(
                revision_id=revision.id,
                employee_id=ab.employee_id,
                employee_name=emp_names.get(ab.employee_id, ""),
                original_absence_id=ab.id,
                start_date=ab.start_date,
                end_date=ab.end_date,
                reason_id=ab.reason_id,
                reason_label=reasons.get(ab.reason_id) if ab.reason_id else None,
                hours_total=_resolve_absence_hours(ab, capacity_svc),
            ))

    from app.services.team_estimates import freeze
    freeze(db, scenario, revision)
    scenario.status = "approved"

    # Помечаем существующие ResourcePlan этого сценария как stale —
    # утверждение могло изменить состав инициатив, нужно пересчитать.
    from app.services.team_estimates import mark_plans_stale
    plans_to_stale = mark_plans_stale(db, scenario_id)

    # Cleanup при approve.
    # 1) Descendants утверждённых инициатив — из всех черновых и текущего
    #    сценария (only non-included).
    # 2) Архивированные BacklogItem и задачи чужой команды — из текущего
    #    сценария (only non-included).
    # Другие approved-сценарии не трогаем (политика «не редактируем чужой
    # утверждённый план»).
    descendant_ids = descendant_backlog_ids_of_included_ancestors(db)
    draft_scenario_ids = [
        sid
        for (sid,) in db.query(PlanningScenario.id)
        .filter(PlanningScenario.status == "draft")
        .all()
    ]
    if descendant_ids:
        target_scenario_ids = draft_scenario_ids + [scenario_id]
        db.query(ScenarioAllocation).filter(
            ScenarioAllocation.backlog_item_id.in_(descendant_ids),
            ScenarioAllocation.scenario_id.in_(target_scenario_ids),
            ScenarioAllocation.included_flag.is_(False),
        ).delete(synchronize_session=False)

    # Архивированные / задачи чужой команды в текущем сценарии.
    bad_team_or_archived_q = (
        db.query(ScenarioAllocation.id)
        .join(BacklogItem, ScenarioAllocation.backlog_item_id == BacklogItem.id)
        .outerjoin(Issue, BacklogItem.issue_id == Issue.id)
        .filter(
            ScenarioAllocation.scenario_id == scenario_id,
            ScenarioAllocation.included_flag.is_(False),
        )
    )
    archived_or_wrong_team_filter = [BacklogItem.archived_at.isnot(None)]
    if scenario.team:
        archived_or_wrong_team_filter.append(
            and_(BacklogItem.issue_id.isnot(None), Issue.team != scenario.team, BacklogItem.id.notin_(projects))
        )
    bad_alloc_ids = [
        aid
        for (aid,) in bad_team_or_archived_q.filter(or_(*archived_or_wrong_team_filter)).all()
    ]
    if bad_alloc_ids:
        db.query(ScenarioAllocation).filter(
            ScenarioAllocation.id.in_(bad_alloc_ids)
        ).delete(synchronize_session=False)

    db.commit()
    entities = ["planning", "backlog"]
    if plans_to_stale:
        entities.append("resource_planning")
    event_bus.publish_nowait({"type": "entity_changed", "entities": entities})
    db.refresh(scenario)
    return _to_scenario_resp(scenario)


@router.get("/scenarios/{scenario_id}/capacity-diff")
def get_capacity_diff(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """Сравнивает текущие отсутствия с данными на момент утверждения."""
    scenario = db.get(PlanningScenario, scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    if scenario.status != "approved":
        return CapacityDiffResponse(has_changes=False, changed_employees=[])

    revision = (
        db.query(ScenarioRevision)
        .filter(ScenarioRevision.scenario_id == scenario_id)
        .order_by(ScenarioRevision.revision_number.desc())
        .first()
    )
    if not revision:
        return CapacityDiffResponse(has_changes=False, changed_employees=[])

    # Quarter date range
    q_num = int(str(scenario.quarter).replace("Q", ""))
    q_months = QUARTER_MONTHS[q_num]
    import calendar as cal_mod
    from datetime import date as date_t
    quarter_start = date_t(scenario.year, q_months[0], 1)
    quarter_end = date_t(scenario.year, q_months[-1],
                         cal_mod.monthrange(scenario.year, q_months[-1])[1])

    # Load absence snapshots
    snaps = (
        db.query(ScenarioAbsenceSnapshot)
        .filter(ScenarioAbsenceSnapshot.revision_id == revision.id)
        .all()
    )
    # Load capacity snapshots for available_hours comparison
    cap_snaps: dict[tuple, float] = {
        (s.employee_id, s.year, s.month): s.available_hours
        for s in db.query(ScenarioCapacitySnapshot)
        .filter(ScenarioCapacitySnapshot.revision_id == revision.id)
        .all()
    }

    snap_emp_ids = (
        {s.employee_id for s in snaps if s.employee_id}
        | {k[0] for k in cap_snaps if k[0]}
    )

    # Распределение по группам: снимок утверждения vs сейчас. Сравниваем, только
    # если деление было на момент утверждения — иначе все люди команды
    # оказались бы «изменёнными».
    team_snaps = {
        s.employee_id: s.subgroup_name
        for s in db.query(ScenarioTeamSnapshot)
        .filter(ScenarioTeamSnapshot.revision_id == revision.id)
        .all()
        if s.employee_id
    }
    group_changes: dict[str, tuple[Optional[str], Optional[str]]] = {}
    if scenario.team and any(team_snaps.values()):
        current_labels = ss.quarter_labels(db, scenario.team, quarter_start, quarter_end)
        for emp_id, before in team_snaps.items():
            after = current_labels.get(emp_id)
            if before != after:
                group_changes[emp_id] = (before, after)

    emp_ids = list(snap_emp_ids | set(group_changes))
    if not emp_ids:
        return CapacityDiffResponse(has_changes=False, changed_employees=[])

    # Current absences
    current_absences = (
        db.query(Absence)
        .filter(
            Absence.employee_id.in_(emp_ids),
            Absence.start_date <= quarter_end,
            Absence.end_date >= quarter_start,
        )
        .all()
    )

    # Load reason labels for current absences
    reason_ids = list({a.reason_id for a in current_absences if a.reason_id})
    reasons: dict[str, str] = {}
    if reason_ids:
        reasons = {
            r.id: r.label
            for r in db.query(AbsenceReason).filter(AbsenceReason.id.in_(reason_ids)).all()
        }

    employees = {e.id: e for e in db.query(Employee).filter(Employee.id.in_(emp_ids)).all()}

    # Build snap index
    snap_by_emp: dict[str, list] = {}
    for s in snaps:
        snap_by_emp.setdefault(s.employee_id, []).append(s)

    current_by_emp: dict[str, list] = {}
    for a in current_absences:
        current_by_emp.setdefault(a.employee_id, []).append(a)

    # Состав на момент утверждения vs сейчас: кто выбыл из команды.
    left_dates: dict[str, date_t] = {}
    if scenario.team:
        current_intervals = team_membership.member_intervals(
            db, [scenario.team], quarter_start, quarter_end
        )
        for emp_id in emp_ids:
            spans = current_intervals.get(emp_id)
            if not spans:
                # Выбыл до начала квартала — дата выбытия для показа = начало квартала.
                left_dates[emp_id] = quarter_start
                continue
            last_end = spans[-1][1]
            if last_end < quarter_end:
                left_dates[emp_id] = last_end + timedelta(days=1)

    capacity_svc = CapacityService(db)
    changed_employees: list[EmployeeDiff] = []

    for emp_id in emp_ids:
        month_diffs: list[MonthDiff] = []
        snapped_by_orig_id = {
            s.original_absence_id: s
            for s in snap_by_emp.get(emp_id, [])
            if s.original_absence_id
        }
        current_ids = {a.id for a in current_by_emp.get(emp_id, [])}

        for month in q_months:
            snap_avail = cap_snaps.get((emp_id, scenario.year, month))
            if snap_avail is None:
                continue
            # TODO: monthly_capacity computes fact_hours unnecessarily here; refactor to available_hours_for_month
            mc = capacity_svc.monthly_capacity(emp_id, scenario.year, month)
            # Та же доля участия в команде, что применена в снимке —
            # CapacityService про команды не знает.
            share = (
                team_membership.month_membership_share(
                    db, [scenario.team], emp_id, scenario.year, month
                )
                if scenario.team
                else 1.0
            )
            current_avail = round(mc.available_hours * share, 2)
            delta = round(current_avail - snap_avail, 2)

            absence_changes: list[AbsenceChange] = []
            # Removed: in snapshot but not in current
            for orig_id, snap_ab in snapped_by_orig_id.items():
                if orig_id not in current_ids:
                    if (snap_ab.start_date.month == month and snap_ab.start_date.year == scenario.year) \
                       or (snap_ab.end_date.month == month and snap_ab.end_date.year == scenario.year):
                        absence_changes.append(AbsenceChange(
                            type="removed",
                            start_date=snap_ab.start_date,
                            end_date=snap_ab.end_date,
                            reason=snap_ab.reason_label,
                            hours=snap_ab.hours_total if snap_ab.hours_total is not None else 0.0,
                        ))
            # Added: in current but not in snapshot
            for cur_ab in current_by_emp.get(emp_id, []):
                if cur_ab.id not in snapped_by_orig_id:
                    if (cur_ab.start_date.month == month and cur_ab.start_date.year == scenario.year) \
                       or (cur_ab.end_date.month == month and cur_ab.end_date.year == scenario.year):
                        absence_changes.append(AbsenceChange(
                            type="added",
                            start_date=cur_ab.start_date,
                            end_date=cur_ab.end_date,
                            reason=reasons.get(cur_ab.reason_id) if cur_ab.reason_id else None,
                            hours=_resolve_absence_hours(cur_ab, capacity_svc),
                        ))

            if abs(delta) > 0.1 or absence_changes:
                month_diffs.append(MonthDiff(
                    year=scenario.year,
                    month=month,
                    snapshot_available_hours=snap_avail,
                    current_available_hours=current_avail,
                    delta_hours=delta,
                    absence_changes=absence_changes,
                ))

        left_at = left_dates.get(emp_id)
        if month_diffs or left_at or emp_id in group_changes:
            emp = employees.get(emp_id)
            before, after = group_changes.get(emp_id, (None, None))
            changed_employees.append(EmployeeDiff(
                employee_id=emp_id,
                employee_name=emp.display_name if emp else emp_id,
                months=month_diffs,
                left_team_at=left_at,
                subgroup_before=before,
                subgroup_after=after,
            ))

    return CapacityDiffResponse(
        has_changes=len(changed_employees) > 0,
        changed_employees=changed_employees,
    )


@router.patch("/scenarios/{scenario_id}/acknowledge-drift", response_model=dict)
def acknowledge_capacity_drift(
    scenario_id: str,
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Пометить изменения доступности как просмотренные."""
    scenario = db.get(PlanningScenario, scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    if scenario.status != "approved":
        raise HTTPException(status_code=400, detail="Only approved scenarios can acknowledge drift")
    scenario.capacity_drift_acknowledged_at = datetime.utcnow()
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning"]})
    return {"ok": True}


@router.post(
    "/scenarios/{scenario_id}/revert-to-draft", response_model=ScenarioResponse
)
def revert_scenario(
    scenario_id: str,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Вернуть утверждённый сценарий в черновик для редактирования.

    Сохраняем отметки, историю и категории задач. Доступность для остальных
    сценариев определяется составом действующих утверждений.
    """
    begin_plan_change(db)
    scenario = db.get(PlanningScenario, scenario_id, with_for_update=True)
    quarter_results.check_team(scenario, user)
    if scenario.status != "approved":
        raise HTTPException(409, "Сценарий уже в черновике. Обновите страницу")

    from app.services.project_quarters import approved_items
    from app.services.team_estimates import apply as apply_project_estimates
    from app.services.team_estimates import set_hours
    frozen = approved_items(db, scenario.id)
    scenario.status = "draft"
    db.flush()
    if frozen:
        allocations = db.query(ScenarioAllocation).filter(
            ScenarioAllocation.scenario_id == scenario_id,
            ScenarioAllocation.included_flag.is_(True),
            ScenarioAllocation.backlog_item_id.in_(frozen.keys()),
        )
        for alloc in allocations:
            hours = frozen[alloc.backlog_item_id][2]
            if effective_estimate_hours(alloc) != hours:
                set_hours(alloc, hours)

    apply_exclusions(db, scenario)
    apply_project_estimates(db, scenario, fill_missing=True)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning", "backlog"]})
    db.refresh(scenario)
    return _to_scenario_resp(scenario)


@router.get("/scenarios/{scenario_id}/rules", response_model=List[ScenarioRuleOut])
def get_scenario_rules(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """Список правил обязательных работ для сценария."""
    if not db.get(PlanningScenario, scenario_id):
        raise HTTPException(status_code=404, detail="Сценарий не найден")
    return db.query(ScenarioRule).filter(ScenarioRule.scenario_id == scenario_id).all()


@router.put("/scenarios/{scenario_id}/rules", response_model=List[ScenarioRuleOut])
def replace_scenario_rules(
    scenario_id: str,
    body: ScenarioRulesReplaceBody,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Атомарно заменить правила обязательных работ сценария."""
    quarter_results.check_team(db.get(PlanningScenario, scenario_id), user)
    db.query(ScenarioRule).filter(ScenarioRule.scenario_id == scenario_id).delete()
    for r in body.rules:
        db.add(
            ScenarioRule(
                scenario_id=scenario_id,
                role=r.role,
                work_type_id=r.work_type_id,
                percent_of_norm=r.percent_of_norm,
            )
        )
    db.commit()
    return db.query(ScenarioRule).filter(ScenarioRule.scenario_id == scenario_id).all()


@router.post(
    "/scenarios/{scenario_id}/copy-rules-from-scenario",
    response_model=List[ScenarioRuleOut],
)
def copy_rules_from_scenario(
    scenario_id: str,
    source_scenario_id: str = Query(..., description="ID сценария-источника правил"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Заменить правила сценария правилами другого (утверждённого) сценария."""
    sc = db.get(PlanningScenario, scenario_id)
    quarter_results.check_team(sc, user)
    _require_draft(sc)

    if source_scenario_id == scenario_id:
        raise HTTPException(
            status_code=400,
            detail="Источник и приёмник — один и тот же сценарий",
        )

    source = db.get(PlanningScenario, source_scenario_id)
    if not source:
        raise HTTPException(status_code=404, detail="Сценарий-источник не найден")

    source_rules = (
        db.query(ScenarioRule)
        .filter(ScenarioRule.scenario_id == source_scenario_id)
        .all()
    )
    if not source_rules:
        raise HTTPException(
            status_code=404,
            detail=f"В сценарии «{source.name}» нет правил для копирования",
        )

    db.query(ScenarioRule).filter(ScenarioRule.scenario_id == scenario_id).delete()
    for r in source_rules:
        db.add(
            ScenarioRule(
                scenario_id=scenario_id,
                role=r.role,
                work_type_id=r.work_type_id,
                percent_of_norm=r.percent_of_norm,
            )
        )
    db.commit()
    return db.query(ScenarioRule).filter(ScenarioRule.scenario_id == scenario_id).all()


@router.post(
    "/scenarios/{scenario_id}/sync-backlog",
    response_model=List[AllocationResponse],
)
def sync_backlog(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """Досоздать allocations для новых BacklogItem, которых не было при
    создании сценария. Недоступные больше не предлагать.

    Только для draft-сценариев.
    """
    # Под замком: параллельный вызов досоздал бы те же строки ещё раз.
    scenario = db.get(PlanningScenario, scenario_id, with_for_update=True)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    _require_draft(scenario)

    return list_scenario_allocations(scenario_id, db)


@router.get(
    "/scenarios/{scenario_id}/allocations",
    response_model=List[AllocationResponse],
)
def list_scenario_allocations(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """Список раскладок сценария c денормализованными полями бэклога.

    Сортировка по сохранённому порядку сценария.
    """
    scenario = db.get(PlanningScenario, scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")

    # Под одной блокировкой сворачиваем прежние этапы и добавляем новые строки.
    changed = False
    if scenario.status == "draft":
        from app.services.team_estimates import fold_stages
        scenario = db.query(PlanningScenario).filter_by(id=scenario_id).populate_existing().with_for_update().one()
        changed = fold_stages(db, scenario)

    items = candidates(db, scenario)
    available = {item.id for item in items}
    if scenario.status == "draft":
        existing = dict(db.query(ScenarioAllocation.backlog_item_id, ScenarioAllocation.sort_order)
                        .filter_by(scenario_id=scenario_id).all())
        missing = [item for item in items if item.id not in existing]
        if missing:
            _append_candidates(db, scenario, missing, max((v or 0 for v in existing.values()), default=0))
            changed = True
        if changed:
            db.commit()

    query = (
        db.query(ScenarioAllocation, BacklogItem)
        .join(BacklogItem, ScenarioAllocation.backlog_item_id == BacklogItem.id)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(ScenarioAllocation.scenario_id == scenario_id)
    )

    # Сохранённые отметки остаются при закрытии проекта. Устаревшие
    # неотмеченные строки скрываем без потери ручных оценок и порядка.
    query = query.filter(or_(ScenarioAllocation.included_flag.is_(True),
                             BacklogItem.id.in_(available)))

    rows = (
        query.order_by(
            # Per-scenario manual order (sort_order). NULL — в конец как fallback.
            ScenarioAllocation.sort_order.is_(None),
            ScenarioAllocation.sort_order,
            BacklogItem.title,
        )
        .all()
    )
    if scenario.status == "approved":
        from app.services.project_quarters import plan_view
        rows = list(zip(plan_view(db, (alloc for alloc, _ in rows)), (item for _, item in rows)))
    # Lookup для автоматического разрешения роли по имени из Jira, когда
    # assignee_employee_id не заполнен вручную.
    active_employees = db.query(Employee).filter(Employee.is_active == True).all()  # noqa: E712
    emp_role_by_name = {e.display_name: e.role for e in active_employees if e.role}

    # Иерархия: выявить items, у которых есть дочерние задачи в этом же
    # наборе (по цепочке parent_id Issue). Один запрос на все issue_id.
    backlog_issue_ids = {item.issue_id for _, item in rows if item.issue_id is not None}
    if backlog_issue_ids:
        issue_rows = db.query(Issue.id, Issue.parent_id).filter(Issue.id.in_(backlog_issue_ids)).all()
        parent_map = {iid: pid for iid, pid in issue_rows}
        parents_in_backlog: set = {pid for pid in parent_map.values() if pid is not None and pid in backlog_issue_ids}
    else:
        parents_in_backlog = set()

    subgroup_by_employee = _subgroup_by_employee(db, scenario)

    # «В плане у K из N»: эпики мультикомандных RFA и сами RFA, если они в
    # строках, — одним расчётом на весь сценарий. Отсчёт — от квартала сценария.
    row_issues = [item.issue for _, item in rows if item.issue is not None]
    rfa_candidates = {i.id for i in row_issues if issue_is_multi_team(i)}
    rfa_candidates |= {
        i.parent_id for i in row_issues
        if i.parent_id is not None and i.parent_id not in backlog_issue_ids
    }
    progress_by_rfa = multi_team_progress(db, rfa_candidates, period=project_period(scenario))

    def _progress(item: BacklogItem) -> Optional[MultiTeamProgressOut]:
        if item.issue is None or not progress_by_rfa:
            return None
        return MultiTeamProgressOut.from_row(row_progress(
            progress_by_rfa,
            issue_id=item.issue.id, parent_id=item.issue.parent_id,
            team=scenario.team if scenario.team and _initiative(item.issue) else item.issue.team,
        ))

    sources = team_sources(db, scenario.team, [item for _, item in rows],
                           period=project_period(scenario), historical=scenario.status == "approved")
    frozen = approved_projects(db, scenario.id, scenario.team) if scenario.status == "approved" else {}
    ranks = team_priorities(db, [i.id for i in row_issues], scenario.team, project_period(scenario))
    from app.services.team_estimates import draft_rows
    saved = scenario_estimates(db, scenario)
    if scenario.status == "draft":
        rows = [(a, a.backlog_item) for a in draft_rows(db, scenario, (a for a, _ in rows), saved)]
    result = [
        _to_allocation_resp(
            alloc, item, emp_role_by_name, parents_in_backlog, subgroup_by_employee,
            multi_team_progress=_progress(item), ranks=ranks, sources=sources,
            approved=frozen.get(item.id),
            estimate=saved.get(item.issue_id),
        )
        for alloc, item in rows
    ]
    for row in result:
        if row.issue_id in saved and not saved[row.issue_id].hours.get("source"):
            row.project_estimate = "project"
    return result


@router.patch(
    "/scenarios/{scenario_id}/allocations/reorder",
    response_model=List[AllocationResponse],
)
def reorder_allocations(
    scenario_id: str,
    body: AllocationsReorderBody,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Перетащили строки мышкой — переписываем ``sort_order`` подряд: 1, 2, 3, …

    Принимает список ``allocation.id`` в желаемом порядке сверху вниз.
    Идентификаторы не из этого сценария игнорируются. Только для draft.
    Объявлен ВЫШЕ ``patch_allocation`` — иначе ``reorder`` ловится как
    ``{alloc_id}`` и не исполняется.
    """
    scenario = db.get(PlanningScenario, scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    quarter_results.check_team(scenario, user)
    _require_draft(scenario)

    allocs = (
        db.query(ScenarioAllocation)
        .filter(ScenarioAllocation.scenario_id == scenario_id)
        .all()
    )
    by_id = {a.id: a for a in allocs}

    pos = 1.0
    seen: set[str] = set()
    for aid in body.ordered_ids:
        a = by_id.get(aid)
        if a is None or aid in seen:
            continue
        a.sort_order = pos
        pos += 1.0
        seen.add(aid)

    # Те, что не упомянуты — оставляем в конце, сохраняя относительный порядок.
    leftover = sorted(
        (a for a in allocs if a.id not in seen),
        key=lambda a: (a.sort_order is None, a.sort_order or 0.0, a.id),
    )
    for a in leftover:
        a.sort_order = pos
        pos += 1.0

    db.commit()
    return list_scenario_allocations(scenario_id, db)


@router.patch(
    "/scenarios/{scenario_id}/allocations/{alloc_id}",
    response_model=AllocationResponse,
)
def patch_allocation(
    scenario_id: str,
    alloc_id: str,
    data: AllocationPatch,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Обновить одну раскладку: toggle ``included`` и/или задать ``planned_hours``.

    При ``included=True`` и пустом planned_hours — автоматически подставляется
    ``backlog_item.estimate_hours``. При ``included=False`` — planned_hours → 0.
    Разрешено только для draft-сценариев.
    """
    begin_plan_change(db)
    scenario = db.get(PlanningScenario, scenario_id, with_for_update=True)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    quarter_results.check_team(scenario, user)
    _require_draft(scenario)

    alloc = db.get(ScenarioAllocation, alloc_id)
    if not alloc or alloc.scenario_id != scenario_id:
        raise HTTPException(status_code=404, detail="Allocation not found")

    item = db.get(BacklogItem, alloc.backlog_item_id)
    if item is None:
        raise HTTPException(status_code=500, detail="Allocation references missing backlog item")

    patch = data.model_dump(exclude_unset=True)

    project_row = bool(item.issue and _initiative(item.issue))
    if patch.get("included") and not alloc.included_flag:
        if item.issue and item.issue.issue_type in EPICS:
            _, stages, orphans = project_rows(db, item_id=item.id)
            if item.id in stages:
                raise HTTPException(409, "Этап планируется в составе проекта: отметьте проект")
            if item.id in orphans:
                raise HTTPException(409, "У эпика проекта нет инициативы: укажите её или смените категорию")
        if not candidates(db, scenario, only=item):
            raise HTTPException(409, "Задача больше недоступна для планирования. Обновите сценарий")
        if project_row:
            from app.services.team_estimates import candidate_hours, set_hours
            if scenario.team and (period := project_period(scenario)):
                project = db.get(Issue, item.issue_id, with_for_update=True, populate_existing=True)
                db.add(project_for_edit(db, project, scenario.team, period))
            hours = candidate_hours(db, scenario, [(alloc, item)], scenario_estimates(db, scenario))
            if item.id in hours:
                set_hours(alloc, hours[item.id])

    if "included" in patch:
        was_included = bool(alloc.included_flag)
        alloc.included_flag = bool(patch["included"])
        if alloc.included_flag:
            if "planned_hours" not in patch and (alloc.planned_hours or 0) <= 0:
                eff = effective_estimate_hours(alloc)
                alloc.planned_hours = eff["analyst"] + eff["dev"] + eff["qa"] + eff["opo"]
            # Поднимаем строку в самый верх только при переходе False → True.
            # Снятие галочки оставляет sort_order на месте — строка не прыгает.
            if not was_included and data.lift:
                current_min = (
                    db.query(func.min(ScenarioAllocation.sort_order))
                    .filter(ScenarioAllocation.scenario_id == scenario_id)
                    .scalar()
                )
                alloc.sort_order = (current_min if current_min is not None else 1.0) - 1.0
        else:
            alloc.planned_hours = 0
            # В старой версии без карточки инициативы в бэклоге выбор проекта
            # хранится на нескольких этапах. Снимаем отметку всей группы атомарно.
            if (was_included and item.issue and item.issue.issue_type in EPICS
                    and item.issue.parent_id and item.issue.team == scenario.team):
                parent = db.get(Issue, item.issue.parent_id)
                if parent and _initiative(parent):
                    siblings = db.query(BacklogItem.id).join(Issue, Issue.id == BacklogItem.issue_id).filter(
                        Issue.parent_id == parent.id, Issue.team == scenario.team, Issue.issue_type.in_(EPICS))
                    db.query(ScenarioAllocation).filter(
                        ScenarioAllocation.scenario_id == scenario_id,
                        ScenarioAllocation.backlog_item_id.in_(siblings),
                        ScenarioAllocation.included_flag.is_(True),
                    ).update({"included_flag": False, "planned_hours": 0}, synchronize_session="fetch")

    if "planned_hours" in patch:
        alloc.planned_hours = patch["planned_hours"]
    from app.services.team_estimates import mark_plans_stale
    stale = mark_plans_stale(db, scenario_id)
    db.commit()
    change = {"type": "entity_changed", "entities": ["planning", "backlog"] + ["resource_planning"] * bool(stale)}
    if data.tab_id:
        change["allocation_change"] = {"scenario_id": scenario_id, "tab_id": data.tab_id}
    event_bus.publish_nowait(change)
    # Re-load with issue join for response.
    item = (
        db.query(BacklogItem)
        .options(
            joinedload(BacklogItem.issue),
            joinedload(BacklogItem.assignee),
            joinedload(BacklogItem.developer),
        )
        .filter(BacklogItem.id == alloc.backlog_item_id)
        .first()
    )
    from app.services.team_estimates import draft_rows
    estimates = scenario_estimates(db, scenario) if project_row else {}
    shown = draft_rows(db, scenario, [alloc], estimates)[0] if project_row else alloc
    return _to_allocation_resp(
        shown, item, subgroup_by_employee=_subgroup_by_employee(db, scenario),
        ranks=team_priorities(db, [item.issue_id], scenario.team, project_period(scenario)),
        sources=team_sources(db, scenario.team, [item], period=project_period(scenario)),
        estimate=estimates.get(item.issue_id),
    )


def _change_person(
    scenario_id: str, alloc_id: str, data: AllocationPersonPatch,
    db: Session, event_bus: EventBroadcaster, current_user,
) -> AllocationResponse:
    """В черновике назначения проекта общие только для команды и квартала этого сценария."""
    begin_plan_change(db)
    scenario = db.get(PlanningScenario, scenario_id, with_for_update=True, populate_existing=True)
    _require_draft(scenario)
    team = scenario.team
    if current_user.role == "manager" and current_user.default_team != team:
        raise HTTPException(403, "Нет доступа к планированию этой команды")
    alloc = db.query(ScenarioAllocation).filter_by(id=alloc_id, scenario_id=scenario_id).one_or_none()
    if not alloc:
        raise HTTPException(404, "Allocation not found")
    item = db.get(BacklogItem, alloc.backlog_item_id, with_for_update=True, populate_existing=True)
    if not item:
        raise HTTPException(404, "BacklogItem not found")
    patch = data.model_dump(exclude={"people_source_key", "previous"})
    field, value = next(iter(patch.items()))
    if item.issue and _initiative(item.issue):
        project = db.get(Issue, item.issue_id, with_for_update=True, populate_existing=True)
        set_project_person(db, project, team, project_period(scenario), field, value, data.previous)
    else:
        task_team = item.issue.team if item.issue else item.team
        if team and task_team not in (team, None):
            raise HTTPException(409, "Задача больше не относится к этой команде")
        current = people_for(item, team_sources(db, team, [item], period=project_period(scenario)))
        if data.people_source_key != current.people_source_key:
            raise HTTPException(409, "Этап проекта изменился. Проверьте назначения")
        if "previous" in data.model_fields_set and getattr(current, field) != data.previous:
            raise HTTPException(409, "Значение уже изменено. Проверьте назначения")
        validate_people(db, item, patch)
        apply_people(db, item, patch)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning", "backlog", "resource_planning"]})
    return _to_allocation_resp(
        alloc, item, subgroup_by_employee=_subgroup_by_employee(db, scenario),
        ranks=team_priorities(db, [item.issue_id], team, project_period(scenario)),
        sources=team_sources(db, team, [item], period=project_period(scenario)),
        estimate=scenario_estimates(db, scenario).get(item.issue_id) if item.issue and _initiative(item.issue) else None,
    )


@router.patch("/scenarios/{scenario_id}/allocations/{alloc_id}/assignee", response_model=AllocationResponse)
def patch_allocation_assignee(
    scenario_id: str, alloc_id: str, data: AllocationAssigneePatch,
    db: Session = Depends(get_db), event_bus: EventBroadcaster = Depends(get_event_bus),
    current_user=Depends(get_current_user),
):
    return _change_person(scenario_id, alloc_id, data, db, event_bus, current_user)


@router.patch("/scenarios/{scenario_id}/allocations/{alloc_id}/developer", response_model=AllocationResponse)
def patch_allocation_developer(
    scenario_id: str, alloc_id: str, data: AllocationDeveloperPatch,
    db: Session = Depends(get_db), event_bus: EventBroadcaster = Depends(get_event_bus),
    current_user=Depends(get_current_user),
):
    return _change_person(scenario_id, alloc_id, data, db, event_bus, current_user)


@router.patch("/scenarios/{scenario_id}/allocations/{alloc_id}/customer", response_model=AllocationResponse)
def patch_allocation_customer(
    scenario_id: str, alloc_id: str, data: AllocationCustomerPatch,
    db: Session = Depends(get_db), event_bus: EventBroadcaster = Depends(get_event_bus),
    current_user=Depends(get_current_user),
):
    return _change_person(scenario_id, alloc_id, data, db, event_bus, current_user)


@router.patch("/scenarios/{scenario_id}/allocations/{alloc_id}/priority")
def patch_allocation_priority(
    scenario_id: str, alloc_id: str, data: AllocationPriorityPatch,
    db: Session = Depends(get_db), event_bus: EventBroadcaster = Depends(get_event_bus),
    current_user=Depends(get_current_user),
):
    """Приоритет проекта из строки сценария — приоритет команды на квартал сценария.

    В утверждённом плане вместе с ним меняем значение, зафиксированное последним
    утверждением: его показывают сценарий, ресурсный план и выгрузка. Новой версии
    утверждения не создаём. Порядок строк не трогаем, ресурсные планы ждут пересчёта.
    """
    from app.services.team_estimates import mark_priority_stale, project_item_ids
    begin_plan_change(db)
    scenario = db.get(PlanningScenario, scenario_id, with_for_update=True, populate_existing=True)
    quarter_results.check_team(scenario, current_user)
    alloc = db.query(ScenarioAllocation).filter_by(id=alloc_id, scenario_id=scenario_id).one_or_none()
    item = db.get(BacklogItem, alloc.backlog_item_id) if alloc else None
    if not item:
        raise HTTPException(404, "Allocation not found")
    if not item.issue or not _initiative(item.issue):
        raise HTTPException(409, "У этой строки приоритет меняется в самой задаче")
    project = db.get(Issue, item.issue_id, with_for_update=True, populate_existing=True)
    setting = project_for_edit(db, project, scenario.team, project_period(scenario))
    frozen = None
    if scenario.status == "approved":
        last = (db.query(ScenarioRevision.id).filter(ScenarioRevision.scenario_id == scenario_id)
                .order_by(ScenarioRevision.revision_number.desc()).limit(1).scalar_subquery())
        frozen = db.query(ScenarioAllocationSnapshot).filter_by(revision_id=last, backlog_item_id=item.id).first()
        # Старые утверждения без данных команды показывают текущий приоритет квартала.
        if frozen and not frozen.project_people:
            frozen = None
    if (frozen or setting).priority != data.previous:
        raise HTTPException(409, "Приоритет уже изменён. Проверьте новое значение")
    setting.priority = data.priority
    db.add(setting)
    if frozen:
        frozen.priority = data.priority
    mark_priority_stale(db, project_item_ids(db, project.id), scenario.team, project_period(scenario),
                        edited=scenario_id)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": [
        "backlog", "planning", "projects", "resource_planning",
    ]})
    return {"priority": data.priority}


@router.get(
    "/scenarios/{scenario_id}/assignee-candidates",
    response_model=List[CandidateGroupOut],
)
def scenario_assignee_candidates(
    scenario_id: str,
    backlog_item_id: str = Query(..., description="Задача бэклога — строка сценария"),
    phase: Literal["analyst", "dev"] = Query(
        "analyst", description="Колонка: аналитик или разработчик"
    ),
    db: Session = Depends(get_db),
):
    """Кандидаты в аналитики или разработчики строки сценария.

    Все, кто в квартале сценария состоит в какой-либо команде, группами
    «Из Jira» / «Моя команда» / «Другие команды», у каждого — загрузка за
    квартал по опорным планам команд. «Из Jira» — исполнитель задачи в Jira
    (``phase=analyst``) или её «Разработчик» (``phase=dev``). Пустые группы
    не возвращаются.
    """
    scenario = db.get(PlanningScenario, scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    in_scenario = (
        db.query(ScenarioAllocation.id)
        .filter(
            ScenarioAllocation.scenario_id == scenario_id,
            ScenarioAllocation.backlog_item_id == backlog_item_id,
        )
        .first()
    )
    if not in_scenario:
        raise HTTPException(status_code=404, detail="Allocation not found")
    quarter = quarter_num(scenario.quarter)
    if not scenario.year or not quarter:
        raise HTTPException(status_code=400, detail="Год/квартал у сценария не заданы")
    start, end = quarter_bounds(scenario.year, quarter)
    item = (
        db.query(BacklogItem)
        .options(joinedload(BacklogItem.issue))
        .filter(BacklogItem.id == backlog_item_id)
        .first()
    )
    if item and item.issue and _initiative(item.issue):
        item = jira_source(item, team_sources(db, scenario.team, [item], period=project_period(scenario)))
    if phase == "dev":
        # «Из Jira» для разработчика — поле «Разработчик» задачи или её подзадач.
        jira_id = (
            jira_developers_for_items(db, [item], start, end).get(item.id) if item else None
        )
    else:
        jira_id = jira_assignee_id(db, item.issue if item else None)
    groups = candidate_groups(
        db,
        team=scenario.team,
        start=start,
        end=end,
        year=scenario.year,
        quarter=quarter,
        jira_employee_id=jira_id,
    )
    return [asdict(g) for g in groups]


# === Scenario resource base ===
# Ресурс сценария считается по броням опорных планов всех команд — тяжёлая
# работа с базой. Поэтому обычные (не async) функции: FastAPI выполняет их в
# пуле потоков, и расчёт не держит запросы остальных пользователей.

@router.get("/scenarios/{scenario_id}/resource", response_model=ResourceBaseOut)
def scenario_resource(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """Посуточная база ресурса команды для сценария.

    Возвращает доступные проектные часы по каждому сотруднику на каждый
    рабочий день квартала (с учётом отсутствий и обязательных работ).
    """
    sc = db.get(PlanningScenario, scenario_id)
    if not sc:
        raise HTTPException(status_code=404, detail="Сценарий не найден")
    if not sc.team:
        raise HTTPException(status_code=400, detail="Команда у сценария не выбрана")
    if not sc.year or not sc.quarter:
        raise HTTPException(status_code=400, detail="Год/квартал у сценария не заданы")
    base = ResourceBaseService(db).compute(sc)
    return _resource_to_response(base)


@router.get("/scenarios/{scenario_id}/resource-summary", response_model=ResourceSummaryOut)
def scenario_resource_summary(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """Разбивка ресурса команды: норма-часы → обязательные работы → доступно на бэклог."""
    sc = db.get(PlanningScenario, scenario_id)
    if not sc:
        raise HTTPException(status_code=404, detail="Сценарий не найден")
    if not sc.team:
        raise HTTPException(status_code=400, detail="Команда у сценария не выбрана")
    if not sc.year or not sc.quarter:
        raise HTTPException(status_code=400, detail="Год/квартал у сценария не заданы")

    summary = ResourceBaseService(db).compute_summary(sc)
    q_start, q_end = quarter_bounds(summary.year, summary.quarter)

    return ResourceSummaryOut(
        year=summary.year,
        quarter=summary.quarter,
        team=summary.team,
        roles=summary.roles,
        role_employee_names=summary.role_employee_names,
        total_by_role=summary.gross_by_role,
        total=summary.gross_total,
        work_type_rows=[
            WorkTypeRowOut(
                work_type_id=row.work_type_id,
                work_type_label=row.work_type_label,
                by_role=row.hours_by_role,
                by_role_pct=row.pct_by_role,
                total=row.total_hours,
                subtracts_from_pool=row.subtracts_from_pool,
            )
            for row in summary.work_type_rows
        ],
        available_for_backlog_by_role=summary.available_by_role,
        available_for_backlog_total=summary.available_total,
        external_qa_hours=summary.external_qa_hours,
        calendar_gross_by_role=summary.calendar_gross_by_role,
        absence_days_by_employee=summary.absence_days_by_employee,
        subgroups=summary.subgroups,
        gross_by_subgroup_role=summary.gross_by_subgroup_role,
        available_by_subgroup_role=summary.available_by_subgroup_role,
        flow_by_subgroup=[
            {
                "subgroup_id": f.subgroup_id,
                "subgroup_name": f.subgroup_name,
                "out_hours": f.out_hours,
                "in_hours": f.in_hours,
            }
            for f in flow_for_team(db, summary.team, q_start, q_end)
        ] if summary.subgroups else [],
        booked_by_other_teams_by_role=summary.booked_by_other_teams_by_role,
        borrowed_by_other_teams_by_role=summary.borrowed_by_other_teams_by_role,
        primary_normed_by_role=summary.primary_normed_by_role,
        primary_normed_people=summary.primary_normed_people,
        ungrouped_employees=summary.ungrouped_employees,
        qa_counted=summary.qa_counted,
    )


@router.get(
    "/scenarios/{scenario_id}/revisions",
    response_model=List[RevisionOut],
)
def list_scenario_revisions(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """История пересмотров сценария: дифф инициатив и снапшот нормы по каждому утверждению."""
    if not db.get(PlanningScenario, scenario_id):
        raise HTTPException(status_code=404, detail="Scenario not found")

    revisions = (
        db.query(ScenarioRevision)
        .filter(ScenarioRevision.scenario_id == scenario_id)
        .order_by(ScenarioRevision.revision_number)
        .all()
    )

    result = []
    for rev in revisions:
        items = (
            db.query(ScenarioRevisionItem)
            .filter(ScenarioRevisionItem.revision_id == rev.id)
            .all()
        )
        snapshots = (
            db.query(ScenarioCapacitySnapshot)
            .filter(ScenarioCapacitySnapshot.revision_id == rev.id)
            .order_by(
                ScenarioCapacitySnapshot.employee_name,
                ScenarioCapacitySnapshot.month,
            )
            .all()
        )
        result.append(RevisionOut(
            id=rev.id,
            revision_number=rev.revision_number,
            approved_at=rev.approved_at.isoformat(),
            note=rev.note,
            items=[
                RevisionItemOut(
                    backlog_item_id=i.backlog_item_id,
                    backlog_item_name=i.backlog_item_name,
                    action=i.action,
                )
                for i in items
            ],
            capacity_snapshots=[
                CapacitySnapshotOut(
                    employee_id=s.employee_id,
                    employee_name=s.employee_name,
                    year=s.year,
                    month=s.month,
                    norm_hours=s.norm_hours,
                    available_hours=s.available_hours,
                    backlog_pool_hours=s.backlog_pool_hours,
                )
                for s in snapshots
            ],
        ))
    return result


def _state_at_revision(scenario_id: str, revision_number: int, db: Session) -> dict[str, str]:
    """Восстановить набор включённых инициатив на момент ревизии N.

    RevisionItem хранит инкрементальную дельту: action='included' (добавлено),
    action='excluded' (исключено) относительно предыдущей ревизии. Состояние на
    ревизии N = сумма дельт по всем ревизиям ≤ N.
    """
    revisions = (
        db.query(ScenarioRevision)
        .filter(
            ScenarioRevision.scenario_id == scenario_id,
            ScenarioRevision.revision_number <= revision_number,
        )
        .order_by(ScenarioRevision.revision_number)
        .all()
    )
    state: dict[str, str] = {}
    for rev in revisions:
        items = (
            db.query(ScenarioRevisionItem)
            .filter(ScenarioRevisionItem.revision_id == rev.id)
            .all()
        )
        for item in items:
            key = item.backlog_item_id or f"__deleted__{item.id}"
            if item.action == "included":
                state[key] = item.backlog_item_name
            elif item.action == "excluded":
                state.pop(key, None)
    return state


@router.get(
    "/scenarios/{scenario_id}/revisions/diff",
    response_model=RevisionDiffResponse,
)
def diff_scenario_revisions(
    scenario_id: str,
    r1: int = Query(..., ge=1, description="Базовая ревизия"),
    r2: int = Query(..., ge=1, description="Сравниваемая ревизия"),
    db: Session = Depends(get_db),
):
    """Сравнить две ревизии одного сценария: состав инициатив + capacity дельта."""
    if not db.get(PlanningScenario, scenario_id):
        raise HTTPException(status_code=404, detail="Scenario not found")
    if r1 == r2:
        raise HTTPException(status_code=400, detail="r1 and r2 must differ")

    rev1 = (
        db.query(ScenarioRevision)
        .filter(
            ScenarioRevision.scenario_id == scenario_id,
            ScenarioRevision.revision_number == r1,
        )
        .first()
    )
    rev2 = (
        db.query(ScenarioRevision)
        .filter(
            ScenarioRevision.scenario_id == scenario_id,
            ScenarioRevision.revision_number == r2,
        )
        .first()
    )
    if not rev1 or not rev2:
        raise HTTPException(status_code=404, detail="Revision not found")

    state1 = _state_at_revision(scenario_id, r1, db)
    state2 = _state_at_revision(scenario_id, r2, db)

    added = [
        RevisionDiffItem(
            backlog_item_id=k if not k.startswith("__deleted__") else None,
            backlog_item_name=v,
        )
        for k, v in state2.items() if k not in state1
    ]
    removed = [
        RevisionDiffItem(
            backlog_item_id=k if not k.startswith("__deleted__") else None,
            backlog_item_name=v,
        )
        for k, v in state1.items() if k not in state2
    ]
    kept = [
        RevisionDiffItem(
            backlog_item_id=k if not k.startswith("__deleted__") else None,
            backlog_item_name=v,
        )
        for k, v in state2.items() if k in state1
    ]
    added.sort(key=lambda x: x.backlog_item_name)
    removed.sort(key=lambda x: x.backlog_item_name)
    kept.sort(key=lambda x: x.backlog_item_name)

    snaps1 = (
        db.query(ScenarioCapacitySnapshot)
        .filter(ScenarioCapacitySnapshot.revision_id == rev1.id)
        .all()
    )
    snaps2 = (
        db.query(ScenarioCapacitySnapshot)
        .filter(ScenarioCapacitySnapshot.revision_id == rev2.id)
        .all()
    )
    by1: dict[tuple[str, int, int], ScenarioCapacitySnapshot] = {
        (s.employee_id, s.year, s.month): s for s in snaps1
    }
    by2: dict[tuple[str, int, int], ScenarioCapacitySnapshot] = {
        (s.employee_id, s.year, s.month): s for s in snaps2
    }
    emp_names: dict[str, str] = {}
    for s in snaps1 + snaps2:
        emp_names[s.employee_id] = s.employee_name

    keys_by_emp: dict[str, list[tuple[int, int]]] = {}
    for emp_id, year, month in set(by1.keys()) | set(by2.keys()):
        keys_by_emp.setdefault(emp_id, []).append((year, month))

    capacity: list[RevisionDiffEmployee] = []
    for emp_id, ym_list in keys_by_emp.items():
        ym_list.sort()
        months_out: list[RevisionDiffMonth] = []
        total_norm = 0.0
        total_avail = 0.0
        for year, month in ym_list:
            s1 = by1.get((emp_id, year, month))
            s2 = by2.get((emp_id, year, month))
            r1_norm = s1.norm_hours if s1 else 0.0
            r1_avail = s1.available_hours if s1 else 0.0
            r2_norm = s2.norm_hours if s2 else 0.0
            r2_avail = s2.available_hours if s2 else 0.0
            d_norm = round(r2_norm - r1_norm, 2)
            d_avail = round(r2_avail - r1_avail, 2)
            if abs(d_norm) < 0.01 and abs(d_avail) < 0.01:
                continue
            total_norm += d_norm
            total_avail += d_avail
            months_out.append(RevisionDiffMonth(
                year=year, month=month,
                r1_norm_hours=r1_norm, r1_available_hours=r1_avail,
                r2_norm_hours=r2_norm, r2_available_hours=r2_avail,
                delta_norm_hours=d_norm, delta_available_hours=d_avail,
            ))
        if months_out:
            capacity.append(RevisionDiffEmployee(
                employee_id=emp_id,
                employee_name=emp_names.get(emp_id, emp_id),
                months=months_out,
                delta_total_norm_hours=round(total_norm, 2),
                delta_total_available_hours=round(total_avail, 2),
            ))
    capacity.sort(key=lambda e: e.employee_name)

    return RevisionDiffResponse(
        r1=RevisionDiffSide(
            revision_number=rev1.revision_number,
            approved_at=rev1.approved_at.isoformat(),
            note=rev1.note,
            included_count=len(state1),
        ),
        r2=RevisionDiffSide(
            revision_number=rev2.revision_number,
            approved_at=rev2.approved_at.isoformat(),
            note=rev2.note,
            included_count=len(state2),
        ),
        added=added,
        removed=removed,
        kept=kept,
        capacity=capacity,
    )


@router.get(
    "/scenarios/{scenario_id}/continuation-info",
    response_model=ContinuationInfoResponse,
)
def get_continuation_info(
    scenario_id: str, db: Session = Depends(get_db)
) -> ContinuationInfoResponse:
    """Батч-расчёт для всех allocations: списано до начала квартала + флаг продолжения."""
    raw = ContinuationService(db).compute_for_scenario(scenario_id)
    return ContinuationInfoResponse(info_by_allocation_id=raw)


@router.patch("/scenarios/{scenario_id}/allocations/{allocation_id}/override")
def patch_allocation_override(
    scenario_id: str,
    allocation_id: str,
    body: AllocationOverrideRequest,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Перезаписать оценки allocation per-role. Запрещено для approved (409)."""
    scenario = db.get(PlanningScenario, scenario_id)
    if scenario is None:
        raise HTTPException(status_code=404, detail="scenario not found")
    quarter_results.check_team(scenario, user)
    if scenario.status == "approved":
        raise HTTPException(status_code=409, detail="approved scenarios are read-only")

    alloc = db.get(ScenarioAllocation, allocation_id)
    if alloc is None or alloc.scenario_id != scenario_id:
        raise HTTPException(status_code=404, detail="allocation not found in scenario")
    if alloc.backlog_item.issue and _initiative(alloc.backlog_item.issue):
        raise HTTPException(status_code=409, detail="Измените оценку проекта для команды")

    alloc.override_estimate_analyst_hours = body.analyst
    alloc.override_estimate_dev_hours = body.dev
    alloc.override_estimate_qa_hours = body.qa
    alloc.override_estimate_opo_hours = body.opo

    # planned_hours = сумма effective оценок. Только если allocation включена —
    # иначе оставляем 0 (логика toggle единая).
    if alloc.included_flag:
        eff = effective_estimate_hours(alloc)
        alloc.planned_hours = eff["analyst"] + eff["dev"] + eff["qa"] + eff["opo"]

    from app.services.team_estimates import mark_plans_stale
    stale = mark_plans_stale(db, scenario_id)

    # Снимок до commit (ORM caveat).
    snapshot = {
        "id": alloc.id,
        "scenario_id": alloc.scenario_id,
        "backlog_item_id": alloc.backlog_item_id,
        "planned_hours": alloc.planned_hours,
        "override_estimate_analyst_hours": alloc.override_estimate_analyst_hours,
        "override_estimate_dev_hours": alloc.override_estimate_dev_hours,
        "override_estimate_qa_hours": alloc.override_estimate_qa_hours,
        "override_estimate_opo_hours": alloc.override_estimate_opo_hours,
    }
    db.commit()

    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning"] + ["resource_planning"] * bool(stale)})
    return snapshot


# === Generic scenario CRUD routes (must come last) ===


@router.get("/scenarios/{scenario_id}", response_model=ScenarioResponse)
def get_scenario(
    scenario_id: str,
    db: Session = Depends(get_db),
):
    """Получить сценарий по id."""
    scenario = db.get(PlanningScenario, scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    return _to_scenario_resp(scenario)


@router.patch("/scenarios/{scenario_id}", response_model=ScenarioResponse)
def update_scenario(
    scenario_id: str,
    data: ScenarioUpdate,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Обновить сценарий: имя, команда, внешние часы QA (разрешено и для approved)."""
    scenario = db.get(PlanningScenario, scenario_id)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    quarter_results.check_team(scenario, user)
    patch = data.model_dump(exclude_unset=True)
    if "name" in patch:
        scenario.name = patch["name"]
    if "team" in patch:
        if patch["team"] != scenario.team:
            quarter_results.require_team(user, patch["team"])
            if scenario.status == "approved":
                raise HTTPException(409, "Сценарий утверждён. Чтобы сменить команду, верните его в черновик")
        if patch["team"] != scenario.team and db.query(ScenarioAllocation.id).filter(
            ScenarioAllocation.scenario_id == scenario_id,
            ScenarioAllocation.quarter_result.isnot(None),
        ).first():
            raise HTTPException(409, "У команды есть результаты квартала. Создайте сценарий другой команды")
        scenario.team = patch["team"]
    if "external_qa_hours" in patch:
        scenario.external_qa_hours = patch["external_qa_hours"]
    db.commit()
    db.refresh(scenario)
    resp = _to_scenario_resp(scenario)
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning"]})
    return resp


@router.delete("/scenarios/{scenario_id}")
def delete_scenario(
    scenario_id: str,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Удалить сценарий вместе со всеми его раскладками."""
    scenario = db.get(PlanningScenario, scenario_id, with_for_update=True)
    if not scenario:
        raise HTTPException(status_code=404, detail="Scenario not found")
    quarter_results.check_team(scenario, user)
    if scenario.status == "approved":
        raise HTTPException(409, "Сценарий утверждён. Чтобы удалить, сначала верните его в черновик")

    db.query(ScenarioAllocation).filter(
        ScenarioAllocation.scenario_id == scenario_id
    ).delete()
    db.delete(scenario)
    db.commit()
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["planning", "backlog"]})
    return {"status": "deleted", "id": scenario_id}
