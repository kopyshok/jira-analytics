"""Явные пары Discovery и Delivery. Родитель определяет контекст, эпик — команду."""
from collections import defaultdict
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import false, func, or_, update
from sqlalchemy.orm import Query, Session, aliased

from app.models import (BacklogItem, Issue, IssueLink, PlanningScenario,
                        ProjectStage, ScenarioAllocation, Worklog)
from app.models.base import generate_uuid
from app.models.project_stage import TeamProjectQuarter
from app.services.cross_team_occupancy import quarter_num
from app.services.backlog_service import (
    BACKLOG_CATEGORY, BacklogService,
    is_cancel_like, parse_participating_teams,
)
from app.services.category_resolver import CategoryResolver, reset_parent_context
from app.services.plan_common import chunked, subtree_ids
from app.services import mgmt_hours
from app.services.stage_rules import resolved, project_only, project_epics

EPICS = ("Эпик", "Epic")
OPPOSITE = {"delivery": "discovery", "discovery": "delivery"}


class StageEdit(BaseModel):
    team: str = Field(min_length=1, max_length=200)
    kind: Literal["discovery", "delivery"]
    peer: str | None = None
    expected: str | None = Field(default=None, pattern=r"^20[0-9]{2}-Q[1-4]$")
    standalone: bool = False
    version: str | None = None
    peer_version: str | None = None


def _participates(parent, team: str) -> bool:
    return parent.team == team or team in parse_participating_teams(parent.participating_teams)


def _eligible(issue) -> bool:
    return (issue.issue_type in EPICS and issue.category not in ("archive", "archive_target")
            and not is_cancel_like(issue))


def _initiative(parent) -> bool:
    return parent.issue_type.lower().startswith(("инициатива", "initiative"))


def project_period(plan) -> tuple[int, int] | None:
    """Сценарии и ресурсные планы хранят номер квартала в виде Q1…Q4."""
    q = quarter_num(plan.quarter)
    return (plan.year, q) if plan.year and q else None


def project_quarter_rows(
    db: Session, project_ids, teams, period: tuple[int, int],
) -> Query[TeamProjectQuarter]:
    """Последняя запись проекта каждой команды не позднее выбранного квартала.

    Берём строку целиком, чтобы явно очищенное поле не вернулось из более раннего периода.
    """
    row = TeamProjectQuarter
    year, quarter = period
    number = row.year * 4 + row.quarter
    latest = db.query(row.team, row.project_id, func.max(number).label("period")).filter(
        row.project_id.in_(project_ids), number <= year * 4 + quarter,
    )
    if teams:
        latest = latest.filter(row.team.in_(teams))
    last = latest.group_by(row.team, row.project_id).subquery()
    return db.query(row).join(last, (row.team == last.c.team) & (row.project_id == last.c.project_id)
                              & (number == last.c.period))


def project_priorities(db: Session, project_ids, teams, period: tuple[int, int] | None):
    """Приоритет проекта для каждой участвующей команды в выбранном квартале."""
    if not project_ids:
        return {}
    parents = db.query(Issue.id, Issue.issue_type, Issue.team, Issue.participating_teams).filter(
        Issue.id.in_(project_ids))
    result = {}
    for parent in parents:
        if _initiative(parent):
            participants = {parent.team, *parse_participating_teams(parent.participating_teams)}
            result[parent.id] = {name: None for name in (teams or participants) if name and name in participants}
    if result and period:
        rows = project_quarter_rows(db, result.keys(), teams, period)
        for row in rows.with_entities(TeamProjectQuarter.project_id, TeamProjectQuarter.team, TeamProjectQuarter.priority):
            if row.team in result[row.project_id]:
                result[row.project_id][row.team] = row.priority
    return result


def team_priorities(db, ids, team, period):
    """В старых утверждениях строки этапов показывают тот же приоритет проекта."""
    if not ids:
        return {}
    parents = dict(db.query(Issue.id, Issue.parent_id).filter(
        Issue.id.in_(ids), Issue.issue_type.in_(EPICS), Issue.parent_id.isnot(None)).all())
    ranks = project_priorities(db, set(ids) | set(parents.values()), [team] if team else [], period)
    result = {pid: values.get(team) for pid, values in ranks.items()}
    result.update({iid: result[pid] for iid, pid in parents.items() if pid in ranks})
    return result


def linked_peers(db: Session, ids: list[str]) -> dict[str, str]:
    """После смены команды или родителя в Jira устаревшие связи не объединяют часы."""
    other = aliased(ProjectStage)
    epic = aliased(Issue)
    rows = (db.query(ProjectStage.issue_id, ProjectStage.peer_id)
            .join(other, other.issue_id == ProjectStage.peer_id)
            .join(Issue, Issue.id == ProjectStage.issue_id)
            .join(epic, epic.id == other.issue_id)
            .filter(ProjectStage.issue_id.in_(ids), other.peer_id == ProjectStage.issue_id,
                    Issue.team == ProjectStage.team, epic.team == ProjectStage.team,
                    Issue.parent_id == ProjectStage.parent_id, epic.parent_id == Issue.parent_id,
                    Issue.issue_type.in_(EPICS), epic.issue_type.in_(EPICS)))
    pairs = dict(rows.all())
    if not pairs:
        return {}
    eligible = project_epics(db, db.query(Issue).filter(Issue.id.in_(list(pairs))))
    return {key: peer for key,peer in pairs.items() if key in eligible}


def project_roots(db: Session, roots: list[Issue]) -> tuple[list[Issue], dict[str, str]]:
    """Если оба этапа выбраны, показываем одну строку по ключу Delivery."""
    ids = {r.id for r in roots}
    peers = linked_peers(db, list(ids))
    if not peers:
        return roots, {}
    hidden = {sid for (sid,) in db.query(ProjectStage.issue_id).filter(
        ProjectStage.kind == "discovery", ProjectStage.issue_id.in_(list(peers)),
        ProjectStage.peer_id.in_(list(ids)),
    )}
    return [r for r in roots if r.id not in hidden], {k: v for k, v in peers.items() if k not in hidden}


def _plans(db: Session, ids: list[str], team: str) -> dict[str, list[str]]:
    plans = defaultdict(list)
    for iid, year, quarter in (
        db.query(BacklogItem.issue_id, PlanningScenario.year, PlanningScenario.quarter)
        .join(ScenarioAllocation, ScenarioAllocation.backlog_item_id == BacklogItem.id)
        .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
        .filter(BacklogItem.issue_id.in_(ids), ScenarioAllocation.included_flag.is_(True),
                PlanningScenario.team == team, PlanningScenario.status == "approved")
        .order_by(PlanningScenario.year, PlanningScenario.quarter)
    ):
        plans[iid].append(f"{year}-{quarter}")
    return plans


def stage_index(db: Session, team: str, period: tuple[int, int] | None = None,
                subgroups: list[str] | None = None) -> dict:
    """Соседние эпики и пропущенные инициативы без выдачи чужих задач."""
    from app.services.project_groups import project_groups
    from app.services.subgroup_filter import NO_SUBGROUP_TOKEN, unrestricted_teams

    cols = (Issue.id, Issue.key, Issue.summary, Issue.team, Issue.issue_type, Issue.status,
            Issue.status_category, Issue.parent_id, Issue.category, Issue.auto_stage, Issue.manual_stage,
            Issue.assigned_subgroup_id, Issue.effective_subgroup_id)
    parents = {p.id: p for p in db.query(*cols, Issue.participating_teams).filter(
        or_(Issue.team == team, Issue.participating_teams.contains(team, autoescape=True)),
        or_(Issue.issue_type.like("Инициатива%"), Issue.issue_type.like("Initiative%")),
    ) if _participates(p, team)}
    by_project = project_groups(db, team, parents.values(), period)
    wanted = set(subgroups or []) if team not in unrestricted_teams(db, [team], subgroups) else set()
    if wanted:
        parents = {pid: p for pid, p in parents.items()
                   if wanted.intersection(by_project.get(pid) or [NO_SUBGROUP_TOKEN])}
    own = [e for e in db.query(*cols).filter(Issue.team == team, Issue.issue_type.in_(EPICS))
           if e.parent_id in parents]
    present = {e.parent_id for e in own}
    archived = {iid for iid, in db.query(BacklogItem.issue_id).filter(
        BacklogItem.issue_id.in_(list(parents)), BacklogItem.archived_at.isnot(None))}
    missing = [dict(key=p.key, title=p.summary, subgroup_ids=by_project.get(p.id)) for p in parents.values()
               if p.id not in archived and p.id not in present and p.status_category != "done" and not is_cancel_like(p)
               and p.category not in ("archive", "archive_target")]
    epics = {e.id: e for e in own if _eligible(e)}
    stages = {s.issue_id: s for s in db.query(ProjectStage).filter_by(team=team)
              if s.issue_id in epics and epics[s.issue_id].parent_id == s.parent_id}
    links = defaultdict(set)
    for a, b in db.query(IssueLink.source_issue_id, IssueLink.target_issue_id).filter(
        IssueLink.source_issue_id.in_(list(epics)), IssueLink.target_issue_id.in_(list(epics))
    ):
        if epics[a].parent_id == epics[b].parent_id and a != b:
            links[a].add(epics[b].key)
            links[b].add(epics[a].key)
    plans = _plans(db, list(epics), team)
    trees = project_only(db, subtree_ids(db, list(epics)))
    hours, mgmt = {}, {}
    mgmt_col = mgmt_hours.is_mgmt(db).label("mgmt")
    for batch in chunked([iid for ids in trees.values() for iid in ids]):
        for child, flag, total in (db.query(Worklog.issue_id, mgmt_col, func.sum(Worklog.hours))
                                   .filter(Worklog.issue_id.in_(batch)).group_by(Worklog.issue_id, mgmt_col)):
            (mgmt if flag else hours)[child] = total
    items = []
    for iid, e in epics.items():
        parent = parents[e.parent_id]
        stage = stages.get(iid)
        peer = epics.get(stage.peer_id) if stage and stage.peer_id in stages else None
        items.append(dict(
            key=e.key, title=e.summary, parent=parent.key, parent_title=parent.summary,
            subgroup_id=e.effective_subgroup_id,
            hours=round(sum(hours.get(child, 0) for child in trees[iid]), 2),
            mgmt_hours=round(sum(mgmt.get(child, 0) for child in trees[iid]), 2),
            done=e.status_category == "done", category=e.category, plans=plans[iid],
            jira_links=sorted(links[iid]), kind=resolved(e,stage),
            peer=peer.key if peer else None, expected=stage.expected if stage else None,
            standalone=bool(stage and stage.standalone), version=stage.version if stage else None,
        ))
    # Эпик «Проектов» без инициативы: в план не попадёт, нужна инициатива или другая категория.
    orphans = []
    parent = aliased(Issue)
    for e in db.query(*cols).outerjoin(parent, parent.id == Issue.parent_id).add_columns(parent.issue_type).filter(
        Issue.team == team, Issue.issue_type.in_(EPICS), Issue.category == BACKLOG_CATEGORY,
        Issue.status_category != "done",
    ):
        if wanted and (e.effective_subgroup_id or NO_SUBGROUP_TOKEN) not in wanted:
            continue
        if not (e[-1] or "").lower().startswith(("инициатива", "initiative")) and not is_cancel_like(e):
            orphans.append(dict(key=e.key, title=e.summary, category=e.category))
    return {"items": sorted(items, key=lambda e: e["key"]), "missing": sorted(missing, key=lambda e: e["key"]),
            "orphans": sorted(orphans, key=lambda e: e["key"])}


def _classify(db: Session, issue: Issue, approved: bool) -> None:
    """Старые утверждения и категории сохраняем. Новый этап относится к проектам."""
    if approved or issue.category == BACKLOG_CATEGORY:
        return
    resolver = CategoryResolver(db)
    backlog = BacklogService(db)
    issue.assigned_category = issue.category = BACKLOG_CATEGORY
    issue.category_verified = True
    reset_parent_context(db, issue, resolver)
    backlog.sync_from_issue(issue)
    ids = subtree_ids(db, [issue.id])[issue.id] - {issue.id}
    for child in db.query(Issue).filter(Issue.id.in_(ids), Issue.assigned_category.is_(None)):
        code = resolver.resolve_for_issue(child).category_code
        if child.category != code:
            child.category = code
            backlog.sync_from_issue(child)


def save_stage(db: Session, key: str, data: StageEdit) -> None:
    """Взаимную связь и классификацию обоих эпиков меняем атомарно."""
    if data.peer == key or sum(bool(x) for x in (data.peer, data.standalone, data.expected)) > 1:
        raise HTTPException(422, "Выберите связь, срок ожидания или работу без второго этапа.")
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(ProjectStage).where(false()).values(team=ProjectStage.team))
    first = db.query(Issue).filter_by(key=key, team=data.team).one_or_none()
    if not first or not first.parent_id:
        raise HTTPException(404, "Эпик команды не найден.")
    parent = db.query(Issue).filter_by(id=first.parent_id).with_for_update().one_or_none()
    if not parent or not _initiative(parent) or not _participates(parent, data.team):
        raise HTTPException(422, "Проверьте участие команды в инициативе.")
    issues = {i.key: i for i in db.query(Issue).filter(
        Issue.parent_id == parent.id, Issue.team == data.team, Issue.key.in_([key, data.peer])
    ).populate_existing().order_by(Issue.id).with_for_update() if _eligible(i)}
    if key not in issues or (data.peer and data.peer not in issues):
        raise HTTPException(422, "Выберите эпики одной команды и одной инициативы.")
    peer = issues.get(data.peer)
    current = db.get(ProjectStage, first.id)
    partner = db.get(ProjectStage, peer.id) if peer else None
    if ((current.version if current else None) != data.version
            or (partner.version if partner else None) != data.peer_version):
        raise HTTPException(409, "Этап уже изменён. Обновите список.")
    if partner and (partner.peer_id not in (None, first.id) or partner.kind != OPPOSITE[data.kind]):
        raise HTTPException(409, "У второго эпика уже есть связь или несовместимый тип этапа.")
    if current and current.peer_id and (not peer or current.peer_id != peer.id):
        old = db.get(ProjectStage, current.peer_id)
        if old and old.peer_id == first.id:
            old.peer_id = None
            old.version = generate_uuid()
        current.peer_id = None
        db.flush()
    plans = _plans(db, [i.id for i in issues.values()], data.team)
    # Редактирование этапа не меняет участие команды или состав черновика.
    for issue in issues.values():
        main = issue.id == first.id
        stage = (current if main else partner) or ProjectStage(issue_id=issue.id)
        stage.team = data.team
        stage.parent_id = parent.id
        stage.kind = data.kind if main else OPPOSITE[data.kind]
        issue.manual_stage = stage.kind
        stage.expected = data.expected if main else None
        stage.standalone = main and data.standalone
        stage.peer_id = (peer.id if main else first.id) if peer else None
        stage.version = generate_uuid()
        db.add(stage)
        _classify(db, issue, bool(plans[issue.id]))
    db.commit()
