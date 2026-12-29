"""Результат одной команды по проекту. План фиксируется при утверждении, факт приходит из Jira."""
from collections import defaultdict
from datetime import date
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import AppSetting, BacklogItem, Issue, PlanningScenario, ProjectStage, ScenarioAllocation
from app.models.base import generate_uuid
from app.services import opo_policy
from app.services.backlog_service import CANCEL_STATUSES, is_cancel_like
from app.services.plan_common import quarter_bounds
from app.services.project_stages import _initiative, _participates, project_period
from app.services.stage_rules import EPICS, resolved


# Показ результатов квартала: «Настройки → Планирование». Без записи — выключен.
SETTING_KEY = "planning_quarter_results"


def enabled(db: Session) -> bool:
    """Пока показ выключен, результаты не читаются, не считаются и не меняются; сохранённые лежат как есть."""
    value = db.query(AppSetting.value).filter(AppSetting.key == SETTING_KEY).scalar()
    return (value or "").strip().lower() == "true"


class ResultInput(BaseModel):
    team: str
    approved: bool
    version: str | None
    mode: Literal["work", "deliver"]
    goal: str = Field(default="", max_length=500)
    ids: list[str]


def require_team(user, team: str | None) -> None:
    """Руководитель одной команды меняет только её данные."""
    if user.role == "manager" and (not user.default_team or user.default_team != team):
        raise HTTPException(403, "Нет доступа к данным другой команды")


def check_team(plan: PlanningScenario | None, user) -> None:
    if not plan:
        raise HTTPException(404, "Сценарий не найден")
    require_team(user, plan.team)


def _rows(db: Session, plan: PlanningScenario) -> list:
    """Только отмеченные инициативы. У старых утверждений нет обязательств."""
    rows = (db.query(ScenarioAllocation, Issue)
            .join(BacklogItem, BacklogItem.id == ScenarioAllocation.backlog_item_id)
            .join(Issue, Issue.id == BacklogItem.issue_id)
            .filter(ScenarioAllocation.scenario_id == plan.id, ScenarioAllocation.included_flag.is_(True)))
    return [(a, i) for a, i in rows if _initiative(i)]


def _stages(db: Session, parents: set[str], teams: set[str], start: date, end: date) -> tuple[dict, dict]:
    """Этапы команд (Discovery и Delivery) по текущим правилам, включая закрытые в периоде и опоздавшие.

    Вторым значением — число эпиков без типа этапа: в результат их не выбрать.
    """
    by_project, untyped = defaultdict(dict), defaultdict(int)
    if not parents:
        return by_project, untyped
    rows = (db.query(Issue, ProjectStage).outerjoin(ProjectStage, ProjectStage.issue_id == Issue.id)
            .filter(Issue.parent_id.in_(parents), Issue.team.in_(teams), Issue.issue_type.in_(EPICS))
            .order_by(Issue.key))
    # С квартала отсечки часы ОПЭ уже внутри анализа и разработки.
    roles = ("analyst", "dev", "qa") if opo_policy.is_off(db, start.year, (start.month + 2) // 3) else (
        "analyst", "dev", "qa", "opo")
    for epic, stage in rows:
        if is_cancel_like(epic) or epic.resolution in CANCEL_STATUSES:
            continue
        closed = epic.resolved_at if epic.status_category == "done" else None
        if closed and closed.date() < start:
            continue
        kind = resolved(epic, stage)
        if kind not in ("discovery", "delivery"):
            untyped[epic.parent_id, epic.team] += 1
            continue
        hours = [h for h in (getattr(epic, f"planned_{r}_hours") for r in roles) if h is not None]
        due = epic.planned_end_date or epic.due_date
        by_project[epic.parent_id, epic.team][epic.id] = dict(
            id=epic.id, key=epic.key, title=epic.summary, status=epic.status, kind=kind,
            hours=sum(hours) if hours else None, due=due.date() if due else None,
            closed=closed.date() if closed else None, done=bool(closed and closed.date() <= end),
        )
    return by_project, untyped


def _progress(result: dict, options: dict, end: date) -> dict:
    ids = result["ids"]
    done = sum(bool(options.get(i, {}).get("done")) for i in ids)
    if result["mode"] == "work":
        status = "work"
    elif not ids or not set(ids).issubset(options):
        status = "unconfirmed"
    elif done == len(ids):
        status = "done"
    elif done:
        status = "partial"
    else:
        status = "missed" if date.today() > end else "pending"
    return dict(status=status, done=done, total=len(ids))


def scenario_results(db: Session, plan: PlanningScenario) -> dict:
    period = project_period(plan)
    if not plan.team or not period or not enabled(db):
        return {}
    start, end = quarter_bounds(*period)
    rows = _rows(db, plan)
    stages, untyped = _stages(db, {i.id for _, i in rows}, {plan.team}, start, end)
    items = {}
    for alloc, issue in rows:
        record = alloc.quarter_result
        if record and record["team"] != plan.team:
            continue
        legacy = plan.status == "approved" and not record
        result = record or dict(team=plan.team, mode="work", goal="", ids=[], version=None)
        options = stages[issue.id, plan.team]
        progress = _progress(result, options, end)
        if legacy:
            progress["status"] = "legacy"
        items[alloc.id] = dict(**result, **progress, key=issue.key, title=issue.summary, end=end,
                               untyped=untyped[issue.id, plan.team],
                               options=list(options.values()) if not legacy else [])
    return items


def _record(team: str, goal: str, ids: list[str], late: str | None = None) -> dict:
    """``late`` — дата, когда сдачу назначили уже после утверждения плана."""
    record = dict(team=team, goal=goal, mode="deliver" if goal or ids else "work", ids=ids, version=generate_uuid())
    return {**record, "late": late} if late else record


def save_result(db: Session, plan: PlanningScenario, alloc_id: str, data: ResultInput) -> None:
    """После утверждения сдачу можно назначить и дополнить этапами, но не снять. Часы и снимок не меняются."""
    if not enabled(db):
        raise HTTPException(409, "Результаты квартала выключены в настройках планирования")
    approved = plan.status == "approved"
    period = project_period(plan)
    if not period or not plan.team or plan.team != data.team or data.approved != approved:
        raise HTTPException(409, "Сценарий изменился. Откройте его заново")
    alloc = db.get(ScenarioAllocation, alloc_id, with_for_update=True)
    if not alloc or alloc.scenario_id != plan.id or not alloc.included_flag:
        raise HTTPException(409, "Проект не включён в сценарий")
    issue = alloc.backlog_item.issue
    if not issue or not _initiative(issue) or not _participates(issue, plan.team):
        raise HTTPException(409, "Проверьте проект и участие команды")
    old = alloc.quarter_result or {}
    if old.get("version") != data.version or old.get("team", plan.team) != plan.team:
        raise HTTPException(409, "Результат уже изменён. Откройте его заново")
    goal = data.goal.strip()
    ids = set(data.ids)
    if len(ids) != len(data.ids) or (data.mode == "work" and (goal or ids)):
        raise HTTPException(422, "Проверьте состав этапов и вид результата")
    if data.mode == "deliver" and not ids and not goal:
        raise HTTPException(422, "Выберите этап или опишите результат квартала")
    late = None
    if approved:
        # Прежним планам без результата сдачу задним числом не назначаем.
        accepted = old.get("mode") == "deliver"
        if not old or data.mode != "deliver" or (accepted and (old["goal"] != goal or not set(old["ids"]) < ids)):
            raise HTTPException(409, "После утверждения можно назначить сдачу или добавить этап. "
                                     "Снять связь можно только в черновике")
        late = old.get("late") or (None if accepted else date.today().isoformat())
    options = _stages(db, {issue.id}, {plan.team}, *quarter_bounds(*period))[0][issue.id, plan.team]
    if not ids.issubset(options):
        raise HTTPException(409, "Выберите действующие этапы этого проекта и команды")
    alloc.quarter_result = _record(plan.team, goal, data.ids, late)


def prepare_approval(db: Session, plan: PlanningScenario, versions: dict | None) -> None:
    """Проверяем состав перед записью снимка. Не назначаем обязательства автоматически."""
    period = project_period(plan)
    # Показ выключен: план утверждается без проверки сдачи, сохранённые отметки не трогаем.
    if not plan.team or not period or not enabled(db):
        return
    rows = _rows(db, plan)
    current = {a.id: (a.quarter_result or {}).get("version") for a, _ in rows}
    if versions is not None and current != versions:
        raise HTTPException(409, "Состав проектов или результаты изменились. Проверьте план ещё раз")
    stages = _stages(db, {i.id for a, i in rows if a.quarter_result}, {plan.team}, *quarter_bounds(*period))[0]
    for alloc, issue in rows:
        result = alloc.quarter_result or _record(plan.team, "", [])
        if result["team"] != plan.team or not set(result["ids"]).issubset(stages[issue.id, plan.team]):
            raise HTTPException(409, f"{issue.key} — изменились этапы или команда. Проверьте результат квартала")
        # Новое утверждение принимает сдачу в план: пометка «назначено позже» снимается.
        alloc.quarter_result = {**{k: v for k, v in result.items() if k != "late"}, "version": generate_uuid()}


def dashboard_results(db: Session, allocations: list, teams: dict, year: int, quarter: int) -> dict:
    """Одна инициатива может иметь разные результаты команд. Текст цели в сводку не передаём."""
    if not enabled(db):
        return {}
    start, end = quarter_bounds(year, quarter)
    rows = [(a.backlog_item.issue_id, a.quarter_result) for a in allocations
            if a.quarter_result and a.backlog_item and a.quarter_result["team"] == teams[a.scenario_id]]
    stages = _stages(db, {pid for pid, _ in rows}, set(teams.values()), start, end)[0]
    out = defaultdict(list)
    for pid, result in rows:
        team = result["team"]
        out[pid].append(dict(team=team, **_progress(result, stages[pid, team], end)))
    return out
