"""Фильтр по группам внутри команды — общий для всех витрин.

Второй уровень глобального фильтра приезжает списком идентификаторов групп.
Факт режется по группе задачи, всё «на человека» — по распределению сотрудника
за период, поэтому здесь два разных выражения, а не одно.

Отдельное значение ``__none__`` — «Без группы»: задачи и сотрудники, которых
к группе не приписали. Без него сумма по группам не сходилась бы с командой,
а неприписанный человек пропадал бы из витрин.

Пустой список означает «команда целиком». При выборе нескольких команд
группы одной не должны скрывать работы и сотрудников другой.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import (
    EmployeeTeam, Issue, ScenarioAllocation, ScenarioAllocationSnapshot, ScenarioRevision,
    Team, TeamSubgroup,
)
from app.services import subgroup_shares as ss
from app.services import team_membership as tm

NO_SUBGROUP_TOKEN = "__none__"


def parse_subgroups_csv(raw: Optional[str]) -> list[str]:
    """Разобрать параметр запроса `subgroups` в список идентификаторов."""
    return [g.strip() for g in (raw.split(",") if raw else []) if g.strip()]


def _split(subgroups: list[str]) -> tuple[list[str], bool]:
    ids = [g for g in subgroups if g != NO_SUBGROUP_TOKEN]
    return ids, NO_SUBGROUP_TOKEN in subgroups


def unrestricted_teams(
    db: Session, teams: Optional[list[str]], subgroups: Optional[list[str]]
) -> set[str]:
    """Команды, выбранные целиком вместе с отдельными группами соседей."""
    selected = set(teams or [])
    if not subgroups or not selected:
        return selected
    ids, has_none = _split(subgroups)
    constrained = db.query(Team.name).filter(Team.has_subgroups.is_(True))
    if not has_none:
        constrained = constrained.join(TeamSubgroup, TeamSubgroup.team_id == Team.id).filter(
            TeamSubgroup.id.in_(ids)
        )
    filtered = {name for name, in constrained}
    # Удалённая группа не должна превращать старый фильтр в «показать всех».
    if not filtered and not has_none:
        return set()
    return selected - filtered


def issue_clause(subgroups: Optional[list[str]], whole_teams: Optional[set[str]] = None):
    """Условие на задачу: её действующая группа входит в выбранные."""
    if not subgroups:
        return None
    ids, has_none = _split(subgroups)
    clauses = []
    if ids:
        clauses.append(Issue.effective_subgroup_id.in_(ids))
    if has_none:
        clauses.append(Issue.effective_subgroup_id.is_(None))
    if whole_teams:
        clauses.append(Issue.team.in_(whole_teams))
    if not clauses:
        return None
    return or_(*clauses) if len(clauses) > 1 else clauses[0]


def approved_group_hours(
    db: Session,
    allocations: Sequence[ScenarioAllocation],
    scenario_teams: dict[str, str | None],
    subgroups: Optional[list[str]],
    whole_teams: set[str],
    *,
    include_frozen_totals: bool = False,
) -> dict[str, float | None]:
    """Строки утверждения, видимые в выбранных группах. None — взять весь план строки.

    Для дашборда возвращаем также итог утверждённого проекта из снимка групп.
    У старых утверждений без снимка групп сохраняется прежний источник часов.
    Группа дочерней работы определяет её факт, но не переносит план к соседям.
    """
    from app.services.project_groups import project_groups
    from app.services.project_quarters import _snapshot_hours

    if not allocations:
        return {}
    if not subgroups and not include_frozen_totals:
        return {row.id: None for row in allocations}
    # Последнее утверждение целиком, даже если в нём уже нет прежней группы.
    # Общий запрос для всех команд, без обхода истории для каждой строки.
    latest = (
        db.query(ScenarioRevision.scenario_id, func.max(ScenarioRevision.revision_number).label("number"))
        .filter(ScenarioRevision.scenario_id.in_(list(scenario_teams)))
        .group_by(ScenarioRevision.scenario_id).subquery()
    )
    snapshots = (
        db.query(ScenarioRevision.scenario_id, ScenarioAllocationSnapshot)
        .join(ScenarioRevision, ScenarioRevision.id == ScenarioAllocationSnapshot.revision_id)
        .join(latest, (latest.c.scenario_id == ScenarioRevision.scenario_id)
              & (latest.c.number == ScenarioRevision.revision_number))
        .filter(ScenarioAllocationSnapshot.included_flag.is_(True),
                ScenarioAllocationSnapshot.project_people.is_not(None))
    )
    frozen = {(sid, s.backlog_item_id): s for sid, s in snapshots
              if s.project_people and s.project_people.get("subgroup_ids") is not None}
    legacy: dict[str, list[Issue]] = defaultdict(list)
    selected: dict[str, float | None] = {}
    wanted = set(subgroups or [])
    for allocation in allocations:
        team = scenario_teams[allocation.scenario_id]
        if (wanted and team and team not in whole_teams
                and (allocation.scenario_id, allocation.backlog_item_id) not in frozen
                and allocation.backlog_item and allocation.backlog_item.issue):
            legacy[team].append(allocation.backlog_item.issue)
    groups = {team: project_groups(db, team, issues) for team, issues in legacy.items()}
    for row in allocations:
        if not row.backlog_item:
            continue
        team = scenario_teams[row.scenario_id]
        issue = row.backlog_item.issue
        snapshot = frozen.get((row.scenario_id, row.backlog_item_id))
        hours = sum(_snapshot_hours(snapshot).values()) if snapshot and include_frozen_totals else None
        if wanted and team not in whole_teams:
            ids = None
            if snapshot:
                ids = snapshot.project_people["subgroup_ids"]
            elif team and issue:
                ids = groups.get(team, {}).get(issue.id)
            if ids is None:
                ids = [issue.effective_subgroup_id] if issue and issue.effective_subgroup_id else []
            if not wanted.intersection(ids or [NO_SUBGROUP_TOKEN]):
                continue
            if len(ids) > 1 and not wanted.issuperset(ids):
                by_group = snapshot.project_people.get("subgroup_hours") if snapshot else None
                if by_group:
                    hours = sum(sum(by_group.get(gid, {}).values()) for gid in wanted.intersection(ids))
                elif ids[0] not in wanted:
                    # Один старый план без разбивки учитываем только у первой группы.
                    hours = 0.0
        selected[row.id] = hours
    return selected


def employee_ids(
    db: Session,
    subgroups: Optional[list[str]],
    teams: Optional[list[str]] = None,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> Optional[set[str]]:
    """Сотрудники, у которых была доля в выбранных группах за период. ``None`` — фильтр не задан.

    Период по умолчанию — сегодня; перевёрнутый период (конец раньше начала)
    сужается до одного дня начала. Доля учитывается только в дни участия
    сотрудника в команде. Общий сотрудник попадает в каждую свою группу
    целиком — его показатели не делятся. Команды, в которых нет отбора
    по группам, включаются в том же составе, что без фильтра.
    """
    if not subgroups:
        return None
    ids, has_none = _split(subgroups)
    start = start or date.today()
    end = max(end or start, start)
    wanted = set(ids)

    # Команды выбранных групп — доли читаются только в них.
    group_teams = (
        [
            name
            for (name,) in db.query(Team.name)
            .join(TeamSubgroup, TeamSubgroup.team_id == Team.id)
            .filter(TeamSubgroup.id.in_(ids), Team.has_subgroups.is_(True))
            .distinct()
        ]
        if ids
        else []
    )
    if teams:
        group_teams = [name for name in group_teams if name in teams]
    whole_teams = unrestricted_teams(db, teams, subgroups)
    none_teams = (
        (teams or [t for (t,) in db.query(EmployeeTeam.team).distinct()]) if has_none else []
    )
    needed_teams = list(set(group_teams) | set(none_teams) | whole_teams)
    if not needed_teams:
        return set()

    # Состав и распределения всех нужных команд — одним проходом каждое,
    # а не запросом на команду.
    by_team = tm.intervals_by_team(db, needed_teams, start, end)
    all_emp_ids = {emp_id for per_team in by_team.values() for emp_id in per_team}
    records = ss.load_all(db, all_emp_ids)

    out = {emp_id for team in whole_teams for emp_id in by_team.get(team, {})}
    for team in group_teams:
        for emp_id, spans in by_team.get(team, {}).items():
            recs = records.get((emp_id, team), [])
            if any(ss.groups_between(recs, lo, hi) & wanted for lo, hi in spans):
                out.add(emp_id)
    if has_none:
        for team in none_teams:
            for emp_id, spans in by_team.get(team, {}).items():
                recs = records.get((emp_id, team), [])
                # Записи только начинаются, поэтому достаточно первого дня участия.
                if ss.record_on(recs, spans[0][0]) is None:
                    out.add(emp_id)
    return out


def restrict_to_teams(
    db: Session, subgroups: Optional[list[str]], teams: Optional[list[str]]
) -> list[str]:
    """Оставить только группы выбранных команд.

    Нужно там, где у раздела свой список команд (стол тимлида): группа соседней
    команды не должна опустошать срез — её просто не с чем сопоставить.
    """
    if not subgroups or not teams:
        return []
    ids, has_none = _split(subgroups)
    kept = [
        gid
        for (gid,) in db.query(TeamSubgroup.id)
        .join(Team, Team.id == TeamSubgroup.team_id)
        .filter(TeamSubgroup.id.in_(ids), Team.name.in_(teams))
        .all()
    ] if ids else []
    if has_none:
        kept.append(NO_SUBGROUP_TOKEN)
    return kept


def names(db: Session, subgroups: Optional[list[str]]) -> dict[str, str]:
    """Подписи групп для заголовков и экспортов."""
    if not subgroups:
        return {}
    ids, has_none = _split(subgroups)
    out: dict[str, str] = {}
    if ids:
        rows = (
            db.query(TeamSubgroup.id, TeamSubgroup.name)
            .filter(TeamSubgroup.id.in_(ids))
            .all()
        )
        out.update({gid: name for gid, name in rows})
    if has_none:
        out[NO_SUBGROUP_TOKEN] = "Без группы"
    return out


def roots_matching(
    db: Session, root_ids: list[str], subgroups: Optional[list[str]]
) -> Optional[set[str]]:
    """Инициативы, у которых под ними есть работы выбранных групп.

    Инициативы и эпики заводятся одни на всю команду — своей группы у них
    обычно нет, поэтому решают работы под ними. Инициатива, под которой групп
    вообще не проставили, остаётся видна всем: свежую идею прятать нельзя.

    ``None`` — фильтр не задан.
    """
    if not subgroups or not root_ids:
        return None

    ids, _ = _split(subgroups)

    # Обход вниз по дереву: узел -> его корень-инициатива.
    root_of: dict[str, str] = {rid: rid for rid in root_ids}
    frontier = list(root_ids)
    matched: set[str] = set()
    grouped: set[str] = set()

    while frontier:
        rows = []
        for i in range(0, len(frontier), 400):
            chunk = frontier[i : i + 400]
            rows += (
                db.query(Issue.id, Issue.parent_id, Issue.effective_subgroup_id)
                .filter(Issue.parent_id.in_(chunk))
                .all()
            )
        frontier = []
        for iid, pid, sg in rows:
            if iid in root_of:
                continue
            root = root_of.get(pid)
            if root is None:
                continue
            root_of[iid] = root
            frontier.append(iid)
            if sg:
                grouped.add(root)
                if sg in ids:
                    matched.add(root)

    # Группа у самой инициативы — тоже решение человека, учитываем.
    own = (
        db.query(Issue.id, Issue.effective_subgroup_id)
        .filter(Issue.id.in_(root_ids), Issue.effective_subgroup_id.isnot(None))
        .all()
    )
    for iid, sg in own:
        grouped.add(iid)
        if sg in ids:
            matched.add(iid)

    # Инициатива без единой проставленной группы видна при любом выборе.
    ungrouped = set(root_ids) - grouped
    return matched | ungrouped
