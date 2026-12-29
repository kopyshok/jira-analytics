"""Оценка не включает работы в план. Утверждение сохраняет версию оценки."""
from typing import Iterable, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import false, or_, update
from sqlalchemy.orm import aliased, joinedload
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import BacklogItem, Issue, PlanningScenario, ScenarioAllocation
from app.models.scenario_revision import ScenarioRevision
from app.models.team_estimate import TeamEstimate
from app.models.base import generate_uuid
from app.core.auth_deps import get_current_user
from app.services.project_people import approved_projects
from app.services.project_stages import _initiative, _participates, project_period
from app.services.project_groups import estimate_split, project_groups
from app.services.event_bus import get_event_bus

router = APIRouter()
ROLES = ("analyst","dev","qa","opo")


def rollup(row):
    """Итог по этапам, без добавления общей оценки инициативы Jira."""
    if not row.children or row.project_priorities is None:
        return
    children = [c for c in row.children if c.issue_type in ("Эпик","Epic") and c.team in row.project_priorities]
    if not children:
        return
    row.disputed_roles = []
    row.estimate_candidates = {}
    for role in ROLES:
        field = f"estimate_{role}_hours"
        values = [getattr(c,field) for c in children if getattr(c,field) is not None]
        setattr(row, field, sum(values) if values else None)
    row.estimate_hours = sum(getattr(row,f"estimate_{role}_hours") or 0 for role in ROLES)


class Hours(BaseModel):
    analyst: float = Field(ge=0, allow_inf_nan=False)
    dev: float = Field(ge=0, allow_inf_nan=False)
    qa: float = Field(ge=0, allow_inf_nan=False)
    opo: float = Field(ge=0, allow_inf_nan=False)


class EstimateInput(BaseModel):
    """Оценка проекта командой на квартал: часы по ролям."""
    team: str = Field(min_length=1, max_length=200)
    year: int = Field(ge=2000, le=2099)
    quarter: int = Field(ge=1, le=4)
    scenario: Optional[str] = None
    version: Optional[str] = None
    hours: Hours
    subgroup_ids: list[str] | None = None
    subgroup_hours: dict[str, Hours] | None = None


def period(db,team,year,quarter):
    return db.query(TeamEstimate).filter_by(team=team,year=year,quarter=quarter)


def check_scope(db,user,team,year,quarter,scenario,write=False):
    if user.role.value=="manager" and user.default_team!=team:
        raise HTTPException(403,"Нет доступа к оценкам этой команды")
    if not scenario:
        return "base"
    plan=db.get(PlanningScenario,scenario,with_for_update=write)
    if not plan or (plan.team,plan.year,plan.quarter)!=(team,year,f"Q{quarter}"):
        raise HTTPException(409,"Команда или квартал сценария изменились")
    if plan.status=="approved":
        if write:
            raise HTTPException(409,"Утверждённая версия доступна только для чтения")
        revision=db.query(ScenarioRevision).filter_by(scenario_id=plan.id).order_by(
            ScenarioRevision.revision_number.desc()).first()
        return "revision:"+revision.id if revision else "historical"
    return "draft:"+plan.id


def selected(query,scope):
    rows=query.filter(TeamEstimate.scope.in_(["base",scope] if scope.startswith("draft:") else [scope])).all()
    return {r.project_id:r for r in sorted(rows,key=lambda r:r.scope==scope)}


def _quarter(scenario):
    if scenario.team and scenario.year and scenario.quarter in ("Q1","Q2","Q3","Q4"):
        return int(scenario.quarter[1])


def scenario_estimates(db,scenario):
    """Оценки, действующие для сценария: черновик — свои или базовые, утверждённый — снимок."""
    q=_quarter(scenario)
    if not q:
        return {}
    if scenario.status=="draft":
        return selected(period(db,scenario.team,scenario.year,q),"draft:"+scenario.id)
    revision=db.query(ScenarioRevision).filter_by(scenario_id=scenario.id).order_by(
        ScenarioRevision.revision_number.desc()).first()
    return selected(period(db,scenario.team,scenario.year,q),"revision:"+revision.id) if revision else {}


def _project_allocs(db,scenario,project_ids=None):
    """Строки сценария, где отмечается сам проект (инициатива): {проект: строка}."""
    rows=db.query(ScenarioAllocation,Issue).join(BacklogItem,BacklogItem.id==ScenarioAllocation.backlog_item_id).join(
        Issue,Issue.id==BacklogItem.issue_id).filter(ScenarioAllocation.scenario_id==scenario.id)
    if project_ids is not None:
        rows=rows.filter(Issue.id.in_(project_ids))
    return {issue.id:alloc for alloc,issue in rows if _initiative(issue)}


def _hours(row):
    return {r:float(row.hours.get(r) or 0) for r in ROLES}


def candidate_hours(db: Session, scenario: PlanningScenario, rows: Iterable[tuple[ScenarioAllocation, BacklogItem]],
                    saved: dict[str, TeamEstimate]) -> dict[str, dict[str, float]]:
    """Что подставить в строки черновика сверх уже учтённых часов проекта."""
    from app.services.allocation_estimates import effective_estimate_hours
    from app.services.project_quarters import epic_estimates
    if scenario.status != "draft":
        return {}
    result = {}
    pending = {}
    for alloc, item in rows:
        if not item.issue or not _initiative(item.issue):
            continue
        if item.issue_id in saved:
            # В том числе явная нулевая оценка команды.
            result[item.id] = _hours(saved[item.issue_id])
            continue
        if alloc.included_flag:
            # Ранее выбранный проект мог попасть в план ещё до появления этапа.
            if alloc.planned_hours or any(effective_estimate_hours(alloc).values()):
                continue
        elif any(getattr(alloc, f"override_estimate_{r}_hours") for r in ROLES):
            continue
        else:
            # Не показываем общую оценку Jira у неотмеченного проекта.
            result[item.id] = dict.fromkeys(ROLES, 0.0)
        if scenario.team and _participates(item.issue, scenario.team):
            pending[item.issue_id] = item.id
    if pending and (q := _quarter(scenario)):
        for pid, row in epic_estimates(db, scenario.team, scenario.year, q, set(pending)).items():
            result[pending[pid]] = {r: row[r] for r in ROLES}
    return result


def draft_rows(db: Session, scenario: PlanningScenario, allocations: Iterable[ScenarioAllocation],
               saved: dict[str, TeamEstimate]) -> list[ScenarioAllocation]:
    """Одинаковый расчёт для экрана, выгрузки и ресурсов без записи при чтении."""
    from app.services.project_quarters import view_hours

    rows = list(allocations)
    hours = candidate_hours(db, scenario, ((a, a.backlog_item) for a in rows), saved)
    return [view_hours(a, hours[a.backlog_item_id]) if a.backlog_item_id in hours else a for a in rows]


def stage_groups(db, scenario):
    """Группы отмеченных этапов старого черновика для экрана и прямой выгрузки."""
    from app.services.allocation_estimates import effective_estimate_hours
    from app.services.project_stages import EPICS
    if scenario.status!="draft":
        return
    parent=aliased(Issue)
    rows=db.query(ScenarioAllocation,Issue).join(BacklogItem,BacklogItem.id==ScenarioAllocation.backlog_item_id).join(
        Issue,Issue.id==BacklogItem.issue_id).join(parent,parent.id==Issue.parent_id).filter(
        ScenarioAllocation.scenario_id==scenario.id,ScenarioAllocation.included_flag==True,  # noqa: E712
        Issue.issue_type.in_(EPICS),Issue.team==scenario.team,
        or_(parent.issue_type.like("Инициатива%"),parent.issue_type.like("Initiative%"))).all()
    if not rows:
        return
    groups = {}
    for alloc, issue in rows:
        groups.setdefault(issue.parent_id, []).append(alloc)
    saved = scenario_estimates(db, scenario)
    for item in db.query(BacklogItem).filter(BacklogItem.issue_id.in_(list(groups))):
        stages = groups[item.issue_id]
        estimate = saved.get(item.issue_id)
        hours = _hours(estimate) if estimate else {
            role: sum(effective_estimate_hours(a)[role] for a in stages) for role in ROLES
        }
        yield item, stages, hours


def set_hours(alloc, hours):
    for role, value in hours.items():
        setattr(alloc, f"override_estimate_{role}_hours", value)
    alloc.planned_hours = sum(hours.values()) if alloc.included_flag else 0


def fold_stages(db, scenario, only=None):
    """В черновике заменяем отмеченные этапы одной строкой проекта."""
    groups = [g for g in stage_groups(db, scenario) if only is None or g[0].issue_id in only]
    if not groups:
        return False
    own = _project_allocs(db, scenario, [item.issue_id for item, _, _ in groups])
    for item, stages, hours in groups:
        alloc = own.get(item.issue_id)
        if alloc is None:
            alloc = ScenarioAllocation(scenario_id=scenario.id, backlog_item_id=item.id,
                                       sort_order=min(a.sort_order or 0 for a in stages))
            db.add(alloc)
        alloc.included_flag = True
        set_hours(alloc, hours)
        for stage in stages:
            stage.included_flag = False
            stage.planned_hours = 0
    db.flush()
    return True


def mark_plans_stale(db, scenario_id) -> int:
    """Состав или часы сценария изменились: его ресурсные планы ждут пересчёта."""
    from app.models import ResourcePlan
    plans = db.query(ResourcePlan).filter(ResourcePlan.scenario_id == scenario_id, ResourcePlan.status != "stale").all()
    for plan in plans:
        plan.status = "stale"
    return len(plans)


def mark_priority_stale(db, item_ids, team=None, period=None, *, edited=None) -> None:
    """Приоритет задаёт очередь расчёта: планы, которые берут новое число, ждут пересчёта.

    Утверждённый сценарий хранит своё число, его план меняет только правка в нём
    самом (``edited``). Приоритет проекта действует у команды с квартала ``period``.
    """
    rows = db.query(PlanningScenario, ScenarioAllocation.backlog_item_id).join(
        ScenarioAllocation, ScenarioAllocation.scenario_id == PlanningScenario.id,
    ).filter(ScenarioAllocation.backlog_item_id.in_(item_ids), ScenarioAllocation.included_flag.is_(True))
    for scenario, item_id in rows.all():
        if team and (scenario.team != team or (project_period(scenario) or period) < period):
            continue
        if scenario.id == edited or item_id not in approved_projects(db, scenario.id, scenario.team):
            mark_plans_stale(db, scenario.id)


def project_item_ids(db, project_id) -> list[str]:
    """Строка проекта и его этапы: в старых утверждениях проект выбран этапами."""
    return [i for (i,) in db.query(BacklogItem.id).join(Issue, Issue.id == BacklogItem.issue_id)
            .filter(or_(Issue.id == project_id, Issue.parent_id == project_id))]


def apply(db, scenario, *, fill_missing=False):
    """Записать оценку проекта в его строку черновика. Один источник для итогов,
    ресурсного плана, снимков утверждения и выгрузок."""
    if scenario.status != "draft":
        return False
    estimates = scenario_estimates(db, scenario)
    if not estimates and not fill_missing:
        return False
    query = db.query(ScenarioAllocation).join(BacklogItem).filter(
        ScenarioAllocation.scenario_id == scenario.id,
    ).options(joinedload(ScenarioAllocation.backlog_item).joinedload(BacklogItem.issue))
    condition = BacklogItem.issue_id.in_(estimates.keys())
    if fill_missing:
        condition = or_(condition, ScenarioAllocation.included_flag.is_(True))
    rows = query.filter(condition).all()
    hours = candidate_hours(db, scenario, ((a, a.backlog_item) for a in rows), estimates)
    changed = False
    for alloc in rows:
        h = hours.get(alloc.backlog_item_id)
        if h is None:
            continue
        planned = sum(h.values()) if alloc.included_flag else 0
        if alloc.planned_hours != planned or any(getattr(alloc, f"override_estimate_{r}_hours") != h[r] for r in ROLES):
            set_hours(alloc, h)
            changed = True
    return changed


def freeze(db,scenario,revision):
    """Снимок оценок утверждения: учтённые часы отмеченных проектов,
    в том числе тех, где оценку команды не открывали."""
    from app.services.allocation_estimates import effective_estimate_hours
    q=_quarter(scenario)
    if not q:
        return
    saved=selected(period(db,scenario.team,scenario.year,q),"draft:"+scenario.id)
    for pid,alloc in _project_allocs(db,scenario).items():
        if not alloc.included_flag:
            continue
        used=effective_estimate_hours(alloc)
        hours=dict(saved[pid].hours) if pid in saved else dict(used,mode="project",source=True)
        hours.update(used=used)
        db.add(TeamEstimate(team=scenario.team,year=scenario.year,quarter=q,project_id=pid,
                            scope="revision:"+revision.id,hours=hours))


@router.get("/team-estimates")
def estimates(team:str,year:int,quarter:int=Query(ge=1,le=4),scenario:Optional[str]=None,
              db:Session=Depends(get_db),user=Depends(get_current_user)):
    scope=check_scope(db,user,team,year,quarter,scenario)
    from app.services.project_quarters import epic_estimates, period_hours
    saved = selected(period(db, team, year, quarter), scope)
    values = {pid: dict(**_hours(row), version=row.version) for pid, row in saved.items()}
    if scenario:
        for pid, hours in period_hours(db, db.get(PlanningScenario, scenario)).items():
            if pid not in values or scope.startswith("revision:"):
                values[pid] = hours
    if scope == "base" or scope.startswith("draft:"):
        for pid, hours in epic_estimates(db, team, year, quarter).items():
            values.setdefault(pid, hours)
    if not values:
        return {}
    projects = [i for i in db.query(Issue).filter(Issue.id.in_(values.keys()))
                if _initiative(i) and _participates(i, team)]
    frozen = scope.startswith("revision:")
    groups = {} if frozen else project_groups(db, team, projects, (year, quarter))
    for project in projects:
        row = saved.get(project.id)
        if row:
            split = row.hours.get("subgroup_hours") if frozen else estimate_split(row, groups.get(project.id))
            if split:
                values[project.id]["subgroup_hours"] = split
    return {i.key: values[i.id] for i in projects}


@router.get("/project-quarters/{key}")
def project_quarters(key: str, team: Optional[str] = None,
                     db: Session = Depends(get_db), user=Depends(get_current_user)):
    from app.services.project_quarters import quarter_summary
    if user.role.value == "manager":
        if not user.default_team or (team and team != user.default_team):
            raise HTTPException(403, "Нет доступа к оценкам этой команды")
        team = user.default_team
    project = db.query(Issue).filter_by(key=key).one_or_none()
    if project and project.issue_type in ("Эпик", "Epic") and project.parent_id:
        project = db.get(Issue, project.parent_id)
    if not project or not _initiative(project):
        return None
    if team and not _participates(project, team):
        if user.role.value == "manager":
            return None
        raise HTTPException(403, "Проект не относится к этой команде")
    return dict(key=project.key, **quarter_summary(db, project, team))


@router.put("/team-estimates/{key}")
def save(key:str,body:EstimateInput,db:Session=Depends(get_db),user=Depends(get_current_user)):
    if db.get_bind().dialect.name=="sqlite":
        db.execute(update(TeamEstimate).where(false()).values(scope="base"))
    scope=check_scope(db,user,body.team,body.year,body.quarter,body.scenario,True)
    project=db.query(Issue).filter_by(key=key).with_for_update().one_or_none()
    if not project or not _initiative(project) or not _participates(project,body.team):
        raise HTTPException(409,"Проект не относится к этой команде")
    query=period(db,body.team,body.year,body.quarter).filter_by(project_id=project.id)
    row=selected(query,scope).get(project.id)
    if (row.version if row else None)!=body.version:
        raise HTTPException(409,"Оценка изменилась. Откройте её заново")
    ids = project_groups(db, body.team, [project], (body.year, body.quarter)).get(project.id, [])
    if body.subgroup_ids is not None and sorted(body.subgroup_ids) != sorted(ids):
        raise HTTPException(409, "Состав групп изменился. Откройте оценку заново")
    split = body.subgroup_hours or {}
    if set(split) != (set(ids) if len(ids) > 1 else set()):
        raise HTTPException(422, "Распределите часы по выбранным группам проекта")
    hours = body.hours.model_dump()
    if split:
        from math import isclose
        totals = {role: sum(getattr(h, role) for h in split.values()) for role in ROLES}
        if any(not isclose(hours[r], totals[r], abs_tol=1e-8, rel_tol=0) for r in ROLES):
            raise HTTPException(422, "Сумма часов групп по ролям не совпадает с оценкой проекта")
        hours["subgroup_hours"] = {gid: h.model_dump() for gid, h in split.items()}
    if not row or row.scope!=scope:
        row=TeamEstimate(team=body.team,year=body.year,quarter=body.quarter,project_id=project.id,scope=scope)
        db.add(row)
    row.hours=dict(hours, mode="project")
    row.version=generate_uuid()
    try:
        db.flush()
        # Черновики периода сразу получают новые часы проекта: итог, ресурс, снимки.
        plans=db.query(PlanningScenario).filter_by(team=body.team,year=body.year,
                                                   quarter=f"Q{body.quarter}",status="draft")
        if scope.startswith("draft:"):
            plans=plans.filter(PlanningScenario.id==scope[6:])
        for plan in plans:
            folded = fold_stages(db, plan, only={project.id})
            if apply(db,plan) or folded:
                mark_plans_stale(db, plan.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409,"Оценка уже изменена")
    get_event_bus().publish_nowait({"type":"entity_changed","entities":["backlog","planning","resource_planning"]})
    return dict(**row.hours,version=row.version)
