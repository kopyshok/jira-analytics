"""Группы проекта внутри команды. У каждой команды свой выбор на квартал."""
from collections.abc import Iterable
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Issue
from app.models.team_estimate import TeamEstimate
from app.services.project_stages import EPICS, _eligible, _initiative, _participates, project_quarter_rows
from app.services.subgroup_shares import team_subgroups


def project_groups(
    db: Session, team: str | None, issues: Iterable[Issue], period: tuple[int, int] | None = None,
    *, assignments: dict | None = None,
) -> dict[str, list[str]]:
    """Учитываем только свою команду. Несколько групп появляются лишь после ручного выбора."""
    if not team:
        return {}
    projects = {p.id: p for p in issues if _initiative(p) and _participates(p, team)}
    if not projects:
        return {}
    valid = dict(team_subgroups(db, team))
    if not valid:
        return {}
    if assignments is None:
        assignments = {r.project_id: r for r in project_quarter_rows(db, projects.keys(), [team], period)} if period else {}
    result = {}
    pending = {}
    for pid, issue in projects.items():
        row = assignments.get(pid)
        if row and row.subgroup_ids is not None:
            result[pid] = [gid for gid in row.subgroup_ids if gid in valid]
        elif issue.team == team and issue.assigned_subgroup_id in valid:
            result[pid] = [issue.assigned_subgroup_id]
        else:
            pending[pid] = issue
    if pending:
        # У старых проектов работа команды могла быть обычной задачей.
        # Сначала ищем её эпик, затем прежнюю дочернюю работу.
        stages = db.query(
            Issue.parent_id, Issue.issue_type, Issue.status, Issue.status_category, Issue.category,
            Issue.assigned_subgroup_id, Issue.effective_subgroup_id, Issue.key,
        ).filter(Issue.parent_id.in_(pending.keys()), Issue.team == team)
        for stage in sorted(stages, key=lambda s: (s.issue_type not in EPICS, not _eligible(s),
                                                   s.status_category == "done", not s.assigned_subgroup_id, s.key)):
            if _initiative(stage):
                continue
            gid = stage.assigned_subgroup_id or stage.effective_subgroup_id
            if gid in valid:
                result.setdefault(stage.parent_id, [gid])
        for pid, issue in pending.items():
            gid = issue.effective_subgroup_id if issue.team == team else None
            result.setdefault(pid, [gid] if gid in valid else [])
    return result


def estimate_split(estimate: Optional[TeamEstimate], ids: list[str] | None) -> dict[str, dict[str, float]]:
    """После смены состава нельзя применять доли прежних участников."""
    if not estimate or not ids or len(ids) < 2:
        return {}
    split = estimate.hours.get("subgroup_hours") or {}
    return split if set(split) == set(ids) else {}


def check_distribution(db: Session, scenario, issues: list[Issue]) -> None:
    """Общая оценка должна быть разнесена по участникам до фиксации плана."""
    from app.services.project_stages import project_period
    from app.services.team_estimates import scenario_estimates

    groups = project_groups(db, scenario.team, issues, project_period(scenario))
    shared = {pid: ids for pid, ids in groups.items() if len(ids) > 1}
    if not shared:
        return
    estimates = scenario_estimates(db, scenario)
    missing = [i.key for i in issues if i.id in shared and not estimate_split(estimates.get(i.id), shared[i.id])]
    if missing:
        raise HTTPException(409, "Распределите оценку по группам перед утверждением: " + ", ".join(sorted(missing)))
