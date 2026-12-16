"""Общий отбор активного бэклога и доступных строк квартального плана."""
from sqlalchemy import and_, exists, false, func, or_, update
from sqlalchemy.orm import Session, aliased, joinedload

from app.models import BacklogItem, Issue, PlanningScenario, ScenarioAllocation
from app.models.project_stage import TeamProjectPlanning
from app.services.backlog_service import (
    CANCEL_STATUSES, QUARTERLY_TASKS_CATEGORY, approved_conflict_ids,
    descendant_backlog_ids_of_included_ancestors,
    effective_planning_mode, mode_excluded_backlog_ids, multi_team_lock_enabled,
    parse_participating_teams, project_rows, project_stage_teams, stage_parent, initiative_filter,
)
from app.services.hierarchy_rules import is_planning_leaf, load_rules
from app.services.project_stages import EPICS


def open_parent_stage(parent):
    """Открытая инициатива удерживает в своей ветке и завершённые этапы."""
    card = aliased(BacklogItem)
    return and_(
        Issue.issue_type.in_(EPICS), parent.id.isnot(None), initiative_filter(parent),
        func.coalesce(parent.status_category, "") != "done",
        func.coalesce(parent.status, "").notin_(list(CANCEL_STATUSES)),
        func.coalesce(parent.category, "").notin_(["archive", "archive_target"]),
        ~exists().where(card.issue_id == parent.id, card.archived_at.isnot(None)),
    )


def completed_for_archive(parent):
    return and_(func.coalesce(Issue.status_category, "") == "done", ~open_parent_stage(parent))


def active_items(db: Session, teams: list[str], project_id: str | None = None) -> list[BacklogItem]:
    """Включаем проекты всех участвующих команд, этапы — только своей."""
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

    team_set = set(teams)
    if teams:
        query = query.filter(or_(
            Issue.team.in_(teams),
            and_(BacklogItem.issue_id.is_(None), BacklogItem.team.in_(teams)),
            and_(initiative_filter(),
                 Issue.participating_teams.isnot(None)),
        ))
    cancel_like = Issue.status.in_(list(CANCEL_STATUSES))
    # Старая категория квартала не задаёт ни утверждение, ни завершение проекта.
    stage = open_parent_stage(ParentIssue)
    project = initiative_filter()
    standalone_quarterly = and_(
        ~project, ~stage,
        or_(func.coalesce(Issue.assigned_category, "") == QUARTERLY_TASKS_CATEGORY,
            func.coalesce(Issue.category, "") == QUARTERLY_TASKS_CATEGORY),
    )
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
        or_(BacklogItem.issue_id.is_(None), and_(
            or_(func.coalesce(Issue.status_category, "") != "done", stage),
            ~standalone_quarterly,
            or_(BacklogItem.id.notin_(in_work_ids), project, stage),
            # Этап закрытого или архивного проекта не должен возвращать проект в бэклог.
            or_(~Issue.issue_type.in_(EPICS), ParentIssue.id.is_(None),
                ~initiative_filter(ParentIssue), stage),
        )),
        # Cancel-like статусы — в архив, не сюда
        or_(
            BacklogItem.issue_id.is_(None),
            ~cancel_like,
        ),
    )
    hidden = descendant_backlog_ids_of_included_ancestors(db) - project_rows(db)[1]
    result = []
    items = query.all()
    derived = {item.issue_id for item in items if item.issue and stage_parent(item.issue)}
    stage_teams = project_stage_teams(db, derived)
    for item in items:
        issue = item.issue
        if item.issue_id in derived:
            # Категория этапа подтверждает, что это проект. Своего эпика у каждого участника может не быть.
            participants = {issue.team, *parse_participating_teams(issue.participating_teams)}
            if not participants.intersection(stage_teams.get(item.issue_id, ())):
                continue
        if item.id in hidden:
            continue
        if teams and issue and issue.team not in team_set:
            if not team_set.intersection(parse_participating_teams(issue.participating_teams)):
                continue
        result.append(item)
    return result


def _backlog_item_is_leaf(item: BacklogItem, rules) -> bool:
    """True если связанный Issue — leaf-тип (HierarchyRule is_container=False).

    Leaf-задачи (OS/PMD-доработки) не попадают в сценарии — это
    операционная работа, в планирование пускаются только инициативы
    (RFA / ITL / Цель и т.п.).
    Служебные эпики (Дискавери) листом не считаются — их решает галочка «В план».
    """
    if item.issue_id is None or item.issue is None:
        return False
    issue = item.issue
    project_key = issue.project.key if issue.project else ""
    return is_planning_leaf(
        rules,
        project_key=project_key,
        issue_type=issue.issue_type or "",
        has_parent=issue.parent_id is not None,
    )


def team_choices(db: Session, team: str | None) -> dict[str, bool]:
    if not team:
        return {}
    return dict(db.query(TeamProjectPlanning.project_id, TeamProjectPlanning.included)
                .filter_by(team=team).all())


def begin_plan_change(db: Session):
    """В SQLite FOR UPDATE не работает. Открываем транзакцию записи до чтения."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(TeamProjectPlanning).where(false()).values(included=False))


def uncheck_projects(db: Session, scenario: PlanningScenario, project_ids: set[str]):
    """Снять выбор в черновике, сохранив оценку старых этапов и порядок проекта."""
    if not project_ids or scenario.status != "draft":
        return
    from app.services.team_estimates import fold_stages
    fold_stages(db, scenario, only=project_ids)
    ids = db.query(BacklogItem.id).filter(BacklogItem.issue_id.in_(project_ids))
    db.query(ScenarioAllocation).filter(
        ScenarioAllocation.scenario_id == scenario.id, ScenarioAllocation.backlog_item_id.in_(ids),
        ScenarioAllocation.included_flag.is_(True),
    ).update({"included_flag": False, "planned_hours": 0}, synchronize_session="fetch")


def apply_exclusions(db: Session, scenario: PlanningScenario):
    choices = team_choices(db, scenario.team)
    uncheck_projects(db, scenario, {pid for pid, available in choices.items() if not available})


def project_available(item, choices, lock):
    """Старая галочка «по эпикам» не снимала участие команды в проекте."""
    return choices.get(item.issue_id, item.included_in_planning or
                       effective_planning_mode(item, item.issue, lock) == "by_epics")


def candidates(db: Session, scenario: PlanningScenario) -> list[BacklogItem]:
    """Кандидаты из активного бэклога. Этапы отдельно в сценарий не попадают."""
    items = active_items(db, [scenario.team] if scenario.team else [])
    projects, stages, orphans = project_rows(db)
    blocked = approved_conflict_ids(db, scenario.year, scenario.quarter, projects, scenario.team)
    blocked |= stages | orphans | mode_excluded_backlog_ids(db)
    if scenario.status == "approved":
        # В прежних версиях «Не вошло» не содержало квартальных задач.
        # Возвращаем их в новый подбор, не расширяя уже утверждённые списки.
        blocked.update(item.id for item in items if item.issue and
                       QUARTERLY_TASKS_CATEGORY in (item.issue.category, item.issue.assigned_category))
    rules = load_rules(db)
    lock = multi_team_lock_enabled(db)
    choices = team_choices(db, scenario.team)
    return [
        item for item in items
        if item.id not in blocked and not _backlog_item_is_leaf(item, rules)
        and (project_available(item, choices, lock) if item.id in projects else item.included_in_planning)
    ]


def new_allocation(scenario, item, estimates, order=None):
    """Новая строка черновика получает уже заданную оценку команды на квартал."""
    from app.services.team_estimates import ROLES, _hours, set_hours
    from app.services.backlog_service import is_initiative_type

    alloc = ScenarioAllocation(scenario_id=scenario.id, backlog_item_id=item.id,
                               included_flag=False, planned_hours=0, sort_order=order)
    estimate = estimates.get(item.issue_id)
    if estimate:
        set_hours(alloc, _hours(estimate))
    elif item.issue and is_initiative_type(item.issue.issue_type):
        set_hours(alloc, dict.fromkeys(ROLES, 0.0))
    return alloc


def export_rows(db, scenario, allocations):
    """Проекция черновика без записей в базу, даже если его ещё не открывали."""
    from sqlalchemy.orm.attributes import set_committed_value
    from app.services.team_estimates import scenario_estimates, set_hours, stage_groups

    available = {i.id: i for i in candidates(db, scenario)}
    rows = {a.backlog_item_id: a for a in allocations if a.included_flag or a.backlog_item_id in available}
    from app.services.project_quarters import approved_items, view_hours
    if scenario.status != "draft":
        frozen = approved_items(db, scenario.id)
        return [view_hours(a, frozen[bid][2]) if bid in frozen else a for bid, a in rows.items()]

    from app.services.allocation_estimates import has_override
    from app.services.backlog_service import is_initiative_type
    from app.services.plan_common import ROLES
    estimates = scenario_estimates(db, scenario)
    for bid, alloc in rows.items():
        issue = alloc.backlog_item.issue
        if not alloc.included_flag and not has_override(alloc) and issue and is_initiative_type(issue.issue_type):
            rows[bid] = view_hours(alloc, dict.fromkeys(ROLES, 0.0))

    def virtual(item):
        row = new_allocation(scenario, item, estimates)
        row.id = item.id
        set_committed_value(row, "backlog_item", item)
        rows[item.id] = row
        return row

    for item, stages, hours in stage_groups(db, scenario):
        for stage in stages:
            rows.pop(stage.backlog_item_id, None)
        row = virtual(item)
        row.included_flag = True
        set_hours(row, hours)
    for bid in available.keys() - rows.keys():
        virtual(available[bid])
    return list(rows.values())
