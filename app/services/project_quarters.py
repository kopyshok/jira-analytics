"""План проекта по последним утверждениям, отдельные черновики и факт по дню списания."""
from collections import defaultdict

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.models import (BacklogItem, Employee, Issue, PlanningScenario, ScenarioAllocation,
                        ScenarioAllocationSnapshot, ScenarioRevision, Worklog)
from app.models.team_estimate import TeamEstimate
from app.services import team_membership as tm
from app.services.allocation_estimates import effective_estimate_hours, has_override
from app.services.backlog_service import is_cancel_like
from app.services.plan_common import ROLES, subtree_ids
from app.services.project_stages import EPICS, _initiative
from app.services import mgmt_hours
from app.services.stage_rules import project_only


def _snapshot_hours(row):
    prefix = "override_" if has_override(row) else ""
    return {r: float(getattr(row, f"{prefix}estimate_{r}_hours") or 0) for r in ROLES}


def _combine(rows):
    """Карточка проекта приоритетнее его этапов. Старые этапы складываем один раз."""
    direct = [h for parent, h in rows if parent]
    hours = direct or [h for _, h in rows]
    return {r: round(sum(h[r] for h in hours), 2) for r in ROLES}


def _approved_rows(db: Session, scenario_id: str):
    latest = (db.query(ScenarioRevision.id).filter_by(scenario_id=scenario_id)
              .order_by(ScenarioRevision.revision_number.desc()).limit(1).scalar_subquery())
    return db.query(ScenarioAllocationSnapshot).filter(
        ScenarioAllocationSnapshot.revision_id == latest,
        ScenarioAllocationSnapshot.included_flag.is_(True),
    )


def approved_hours(db: Session, scenario_id: str) -> dict:
    """Во вкладке утверждений фиксируем часы всех строк, включая самостоятельные работы."""
    return {row.backlog_item_id: _snapshot_hours(row) for row in _approved_rows(db, scenario_id)}


def approved_items(db: Session, scenario_id: str) -> dict:
    """Часы проектов и их этапов в последнем утверждении."""
    data = (_approved_rows(db, scenario_id).add_entity(Issue)
            .join(Issue, Issue.id == ScenarioAllocationSnapshot.issue_id))
    parents, items = {}, {}
    for row, issue in data:
        if _initiative(issue):
            items[row.backlog_item_id] = (issue.id, True, _snapshot_hours(row))
        elif issue.issue_type in EPICS and issue.parent_id:
            parents[row.backlog_item_id] = (issue.parent_id, False, _snapshot_hours(row))
    if parents:
        ids = {v[0] for v in parents.values()}
        roots = {i.id for i in db.query(Issue.id, Issue.issue_type).filter(Issue.id.in_(ids)) if _initiative(i)}
        items.update({bid: entry for bid, entry in parents.items() if entry[0] in roots})
    return items


def view_hours(alloc, hours):
    """Подменяем часы только для чтения. Объект из сессии и исходная оценка остаются прежними."""
    from sqlalchemy.orm.attributes import set_committed_value
    row = ScenarioAllocation(id=alloc.id, scenario_id=alloc.scenario_id, backlog_item_id=alloc.backlog_item_id,
                             included_flag=alloc.included_flag, sort_order=alloc.sort_order,
                             involvement_coefficient=alloc.involvement_coefficient,
                             planned_hours=sum(hours.values()) if alloc.included_flag else 0)
    set_committed_value(row, "backlog_item", alloc.backlog_item)
    for role, value in hours.items():
        setattr(row, f"override_estimate_{role}_hours", value)
    return row


def plan_view(db: Session, allocations) -> list:
    """Строки сценариев для расчётов: у утверждённых часы из последней версии.

    Оценки в Jira продолжают меняться после утверждения, поэтому живую карточку
    берём только у черновиков и у строк, которых в версии нет.
    """
    rows = list(allocations)
    approved = [sid for sid, in db.query(PlanningScenario.id).filter(
        PlanningScenario.id.in_({a.scenario_id for a in rows}), PlanningScenario.status == "approved")]
    frozen = {sid: approved_hours(db, sid) for sid in approved}
    out = []
    for alloc in rows:
        hours = frozen.get(alloc.scenario_id, {}).get(alloc.backlog_item_id)
        same = hours is None or hours == effective_estimate_hours(alloc) and (
            not alloc.included_flag or alloc.planned_hours == sum(hours.values()))
        out.append(alloc if same else view_hours(alloc, hours))
    return out


def approved_by_issue(db: Session, plan: PlanningScenario) -> dict:
    """Утверждённые часы по задачам. У проекта старые строки этапов сложены один раз.

    Сценарий, утверждённый до появления версий, читаем по его строкам.
    """
    hours = approved_hours(db, plan.id) or {
        a.backlog_item_id: effective_estimate_hours(a)
        for a in db.query(ScenarioAllocation).options(joinedload(ScenarioAllocation.backlog_item))
        .filter(ScenarioAllocation.scenario_id == plan.id, ScenarioAllocation.included_flag.is_(True))}
    by_issue = {iid: hours[bid] for bid, iid in db.query(BacklogItem.id, BacklogItem.issue_id)
                .filter(BacklogItem.id.in_(hours)) if iid}
    return {**by_issue, **period_hours(db, plan)}


def period_hours(db: Session, plan: PlanningScenario) -> dict:
    """Часы для бэклога, в том числе из прежнего сценария без явной оценки."""
    groups = defaultdict(list)
    if plan.status == "approved":
        for pid, direct, h in approved_items(db, plan.id).values():
            groups[pid].append((direct, h))
    else:
        for alloc, issue in (db.query(ScenarioAllocation, Issue)
                             .join(BacklogItem, BacklogItem.id == ScenarioAllocation.backlog_item_id)
                             .join(Issue, Issue.id == BacklogItem.issue_id)
                             .options(joinedload(ScenarioAllocation.backlog_item))
                             .filter(ScenarioAllocation.scenario_id == plan.id)):
            if not alloc.included_flag and not has_override(alloc):
                continue
            h = effective_estimate_hours(alloc)
            if _initiative(issue) and sum(h.values()):
                groups[issue.id].append((True, h))
            elif alloc.included_flag and issue.issue_type in EPICS and issue.parent_id:
                groups[issue.parent_id].append((False, h))
    return {pid: _combine(values) for pid, values in groups.items()}


def _plans(db: Session, project: Issue, team: str | None):
    scope = or_(Issue.id == project.id, (Issue.parent_id == project.id) & Issue.issue_type.in_(EPICS))
    plans = db.query(PlanningScenario).filter(PlanningScenario.year.isnot(None),
                                             PlanningScenario.quarter.isnot(None),
                                             PlanningScenario.team.isnot(None))
    if team:
        plans = plans.filter(PlanningScenario.team == team)
    by_id = {p.id: p for p in plans}
    if not by_id:
        return
    # Сначала берём последнюю версию целиком. Иначе после исключения проекта
    # поиск по ключу вернул бы его старое утверждение.
    latest = (db.query(ScenarioRevision.scenario_id, func.max(ScenarioRevision.revision_number).label("n"))
              .filter(ScenarioRevision.scenario_id.in_(list(by_id))).group_by(ScenarioRevision.scenario_id).subquery())
    revisions = {rev.id: rev for rev in db.query(ScenarioRevision).join(
        latest, (latest.c.scenario_id == ScenarioRevision.scenario_id) &
                (latest.c.n == ScenarioRevision.revision_number))}
    groups = defaultdict(list)
    for row, iid in (db.query(ScenarioAllocationSnapshot, Issue.id)
                     .join(Issue, Issue.id == ScenarioAllocationSnapshot.issue_id)
                     .filter(ScenarioAllocationSnapshot.revision_id.in_(list(revisions)),
                             ScenarioAllocationSnapshot.included_flag.is_(True), scope)):
        groups[row.revision_id].append((iid == project.id, _snapshot_hours(row)))
    approved = {}
    for rid, rows in groups.items():
        rev = revisions[rid]
        plan = by_id[rev.scenario_id]
        key = (plan.team, plan.year, plan.quarter.upper().lstrip("Q"))
        order = (plan.status == "approved", rev.approved_at, rev.revision_number)
        if key not in approved or order > approved[key][0]:
            approved[key] = (order, plan, rev, _combine(rows))
    for _, plan, rev, hours in approved.values():
        yield plan, rev.revision_number, hours
    from app.services.team_estimates import candidate_hours, scenario_estimates

    drafts = defaultdict(list)
    for alloc, iid in (db.query(ScenarioAllocation, Issue.id)
                       .join(BacklogItem, BacklogItem.id == ScenarioAllocation.backlog_item_id)
                       .join(Issue, Issue.id == BacklogItem.issue_id)
                       .options(joinedload(ScenarioAllocation.backlog_item))
                       .filter(ScenarioAllocation.scenario_id.in_([p.id for p in by_id.values() if p.status == "draft"]),
                               ScenarioAllocation.included_flag.is_(True), scope)):
        hours = effective_estimate_hours(alloc)
        if iid == project.id and not any(hours.values()):
            plan = by_id[alloc.scenario_id]
            suggested = candidate_hours(db, plan, [(alloc, alloc.backlog_item)], scenario_estimates(db, plan))
            hours = suggested.get(alloc.backlog_item_id, hours)
        drafts[alloc.scenario_id].append((iid == project.id, hours))
    for sid, rows in drafts.items():
        yield by_id[sid], None, _combine(rows)


def _facts(db: Session, project: Issue, team: str | None):
    ids = project_only(db, subtree_ids(db, [project.id]))[project.id]
    logs = (db.query(Worklog.employee_id, Worklog.started_at, Worklog.hours, Employee.team)
            .join(Employee, Employee.id == Worklog.employee_id)
            .filter(Worklog.issue_id.in_(ids), mgmt_hours.not_mgmt(db)).all())
    membership = tm.membership_rows(db, list({entry.employee_id for entry in logs}))
    totals = defaultdict(float)
    for eid, stamp, hours, current in logs:
        periods = membership.get(eid, [])
        name = tm.team_on_day(periods, stamp.date()) if periods else current
        if team and name != team:
            continue
        totals[(stamp.year, (stamp.month - 1) // 3 + 1, name or "Без команды")] += hours
    return totals


def _saved_outside_plan(db: Session, project: Issue, team: str | None, included: set[str], visible: list) -> list:
    """Сохранённые оценки могут существовать до сценария и без отметки в нём."""
    query = db.query(TeamEstimate).filter(
        TeamEstimate.project_id == project.id,
        or_(TeamEstimate.scope == "base", TeamEstimate.scope.like("draft:%")),
    )
    if team:
        query = query.filter(TeamEstimate.team == team)
    saved = query.all()
    draft_ids = {row.scope[6:] for row in saved if row.scope.startswith("draft:")} - included
    plans = {p.id: p for p in db.query(PlanningScenario).filter(
        PlanningScenario.id.in_(draft_ids), PlanningScenario.status == "draft"
    )} if draft_ids else {}

    def signature(row):
        return (row["team"], row["year"], row["quarter"], *(row["hours"][k] for k in ROLES))

    shown = {signature(row) for row in visible if row.get("hours")}
    extra = []
    # Сначала оценки конкретных сценариев. Если они унаследовали те же часы,
    # не показываем исходную оценку команды второй раз.
    for row in sorted(saved, key=lambda x: x.scope == "base"):
        value = dict(team=row.team, year=row.year, quarter=row.quarter,
                     hours={r: float(row.hours.get(r) or 0) for r in ROLES})
        if row.scope == "base":
            if signature(value) not in shown:
                extra.append(dict(**value, status="base"))
            continue
        plan = plans.get(row.scope[6:])
        if (plan and (plan.team, plan.year, plan.quarter) == (row.team, row.year, f"Q{row.quarter}")):
            extra.append(dict(**value, status="unselected", name=plan.name))
            shown.add(signature(value))
    return sorted(extra, key=lambda x: (x["year"], x["quarter"], x["team"], x.get("name", "")))


def _open_stages(db: Session, team: str, project_ids: set[str] | None = None):
    """Эпики команды из бэклога, доступные в подсказках к оценке проекта."""
    query = (db.query(Issue, BacklogItem).join(BacklogItem, BacklogItem.issue_id == Issue.id)
             .filter(Issue.parent_id.isnot(None), Issue.team == team, Issue.issue_type.in_(EPICS),
                     BacklogItem.archived_at.is_(None)))
    if project_ids is not None:
        query = query.filter(Issue.parent_id.in_(project_ids))
    for issue, item in query.order_by(Issue.key):
        if issue.status_category == "done" or is_cancel_like(issue) or issue.category in ("archive", "archive_target"):
            continue
        yield issue, {r: float(getattr(item, f"estimate_{r}_hours") or 0) for r in ROLES}


def epic_estimates(db: Session, team: str, year: int, quarter: int,
                   project_ids: set[str] | None = None) -> dict:
    """Единственный ещё не начатый этап команды. До выбора проекта часы не сохраняем."""
    groups = defaultdict(list)
    for epic, hours in _open_stages(db, team, project_ids):
        groups[epic.parent_id].append((epic, hours))
    options = {pid: (epic, hours) for pid, stages in groups.items() if len(stages) == 1
               for epic, hours in stages if epic.status_category == "new" and sum(hours.values()) > 0}
    if not options:
        return {}
    # Прежние планы могли содержать как сам эпик, так и проект целиком.
    epic_ids = {epic.id for epic, _ in options.values()}
    planned = {iid for iid, in (db.query(BacklogItem.issue_id)
               .join(ScenarioAllocation, ScenarioAllocation.backlog_item_id == BacklogItem.id)
               .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
               .filter(BacklogItem.issue_id.in_(epic_ids | options.keys()), ScenarioAllocation.included_flag.is_(True),
                       PlanningScenario.team == team,
                       or_(PlanningScenario.year != year, PlanningScenario.quarter != f"Q{quarter}")))}
    trees = subtree_ids(db, epic_ids)
    logged = {iid for iid, in db.query(Worklog.issue_id).filter(
        Worklog.issue_id.in_(set().union(*trees.values())), Worklog.hours > 0,
        mgmt_hours.not_mgmt(db)).distinct()}
    return {pid: dict(hours, epic=epic.key) for pid, (epic, hours) in options.items()
            if pid not in planned and epic.id not in planned and not trees[epic.id].intersection(logged)}


def quarter_summary(db: Session, project: Issue, team: str | None) -> dict:
    """Одно утверждение и один факт на команду и квартал. Варианты плана отдельно."""
    periods = defaultdict(dict)
    for (year, quarter, name), hours in _facts(db, project, team).items():
        periods[year, quarter, name]["fact"] = round(hours, 2)
    drafts = []
    included = set()
    for plan, revision, hours in _plans(db, project, team):
        quarter = int(plan.quarter.upper().lstrip("Q"))
        if revision is None:
            included.add(plan.id)
            drafts.append(dict(year=plan.year, quarter=quarter, team=plan.team, name=plan.name, hours=hours))
        else:
            periods[plan.year, quarter, plan.team].update(hours=hours, revision=revision, name=plan.name)
    stages = []
    if team:
        for issue, h in _open_stages(db, team, {project.id}):
            stages.append(dict(key=issue.key, title=issue.summary, hours=h))
    history = [dict(year=y, quarter=q, team=t, **row) for (y, q, t), row in sorted(periods.items())]
    return dict(periods=history, estimates=_saved_outside_plan(db, project, team, included, history + drafts),
                drafts=sorted(drafts, key=lambda x: (x["year"], x["quarter"], x["team"], x["name"])), stages=stages)
