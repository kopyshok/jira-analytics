"""Назначения проекта и отдельных этапов без записи в общие поля инициативы."""
from collections import defaultdict
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy.orm import Session, joinedload

from app.models import (
    BacklogItem, Employee, Issue, PlanningScenario, ProjectStage, ScenarioAllocationSnapshot, ScenarioRevision,
)
from app.models.project_stage import TeamProjectQuarter, TeamProjectSettings
from app.services.backlog_service import choose_assignee, choose_customer, is_initiative_type
from app.services.project_stages import EPICS, _eligible, _initiative, _participates, project_quarter_rows
from app.services.project_groups import project_groups
from app.services.stage_rules import resolved


@dataclass(frozen=True)
class ProjectSource:
    people: TeamProjectQuarter | None
    stage: BacklogItem | None
    subgroup_ids: list[str] | None


def jira_source(item: BacklogItem, sources: dict) -> BacklogItem | None:
    source = sources.get(item.id, item)
    return source.stage if isinstance(source, ProjectSource) else source


def team_sources(db: Session, team: str | None, items, *, period: tuple[int, int] | None = None,
                 contexts=(), historical: bool = False) -> dict[str, BacklogItem | ProjectSource | None]:
    """Команда хранит назначения на проекте. Discovery наследует участников своего Delivery."""
    projects = {pid: pid for pid in contexts}
    cards = {}
    initiatives = []
    unavailable = set()
    stages, parents = set(), set()
    for item in items:
        issue = item.issue
        if not issue:
            continue
        if is_initiative_type(issue.issue_type):
            projects[issue.id] = item.id
            if team and _participates(issue, team):
                cards[issue.id] = item.id
                initiatives.append(issue)
            else:
                unavailable.add(item.id)
        elif issue.issue_type in EPICS and issue.parent_id and issue.team == team:
            stages.add(issue.id)
            parents.add(issue.parent_id)
    result = dict.fromkeys(projects.values())
    if not team or not (projects or stages):
        return result
    parents.update(projects)
    rows = (db.query(BacklogItem, ProjectStage)
            .join(Issue, BacklogItem.issue_id == Issue.id)
            .outerjoin(ProjectStage, ProjectStage.issue_id == Issue.id)
            .options(joinedload(BacklogItem.issue), joinedload(BacklogItem.assignee),
                     joinedload(BacklogItem.developer))
            .filter(Issue.team == team, Issue.parent_id.in_(parents), Issue.issue_type.in_(EPICS),
                    BacklogItem.archived_at.is_(None)))
    groups = defaultdict(list)
    for item, link in rows:
        if not _eligible(item.issue):
            continue
        if link and (link.team != team or link.parent_id != item.issue.parent_id):
            link = None
        groups[item.issue.parent_id].append((item, link, resolved(item.issue, link)))

    previous = dict(db.query(TeamProjectSettings.project_id, TeamProjectSettings.people_issue_id).filter(
        TeamProjectSettings.team == team, TeamProjectSettings.project_id.in_(projects.keys()),
        TeamProjectSettings.people_issue_id.isnot(None)).all()) if projects else {}

    def order(item):
        issue = item.issue
        return (issue.status_category == "done", issue.id != previous.get(issue.parent_id), issue.key)

    for pid, group in groups.items():
        deliveries = {it.issue_id: it for it, _, kind in group if kind == "delivery"}
        if pid in projects and projects[pid] not in unavailable:
            # Из Jira показываем кандидатов только по этапу этой команды.
            result[projects[pid]] = min(deliveries.values() or [it for it, _, _ in group], key=order)
        for it, link, kind in group:
            if it.issue_id not in stages or kind != "discovery" or (link and link.standalone):
                continue
            peer = deliveries.get(link.peer_id) if link else None
            if not peer and len(deliveries) == 1 and not (link and link.peer_id):
                peer = next((d for d, ref, k in group if k == "delivery"
                             and not (ref and (ref.standalone or ref.peer_id))), None)
            if peer:
                result[it.id] = peer

    assignments = {}
    if cards and period:
        rows = project_quarter_rows(db, cards.keys(), [team], period)
        assignments = {r.project_id: r for r in rows.options(
            joinedload(TeamProjectQuarter.assignee), joinedload(TeamProjectQuarter.developer)
        )}
    groups_by_project = project_groups(db, team, initiatives, period,
                                       assignments={} if historical else assignments)
    for pid, bid in cards.items():
        result[bid] = ProjectSource(assignments.get(pid), result[bid], groups_by_project.get(pid))
    return result


@dataclass(frozen=True)
class People:
    assignee_employee_id: str | None = None
    assignee_display_name: str | None = None
    assignee_role: str | None = None
    assignee_manual: bool = False
    developer_employee_id: str | None = None
    developer_display_name: str | None = None
    customer: str | None = None
    subgroup_id: str | None = None
    subgroup_ids: list[str] | None = None
    subgroup_hours: dict[str, dict[str, float]] = field(default_factory=dict)
    people_source_key: str | None = None


@dataclass(frozen=True)
class ApprovedProject:
    people: People
    priority: int | None


def approved_projects(db: Session, scenario_id: str | None, team: str | None) -> dict[str, ApprovedProject]:
    """Старые версии содержат назначения владельца. Используем только снимки с данными команды."""
    if not scenario_id or not team:
        return {}
    revision = (db.query(ScenarioRevision.id)
                .join(PlanningScenario, PlanningScenario.id == ScenarioRevision.scenario_id)
                .filter(PlanningScenario.id == scenario_id, PlanningScenario.status == "approved",
                        PlanningScenario.team == team)
                .order_by(ScenarioRevision.revision_number.desc()).limit(1).scalar_subquery())
    snapshots = [s for s in db.query(ScenarioAllocationSnapshot).filter_by(revision_id=revision)
                 if s.project_people and s.backlog_item_id]
    # До введения выбора групп снимок хранил лишь подсказку от одного этапа.
    # Восстанавливаем группу по исходной работе, без назначений нового черновика.
    legacy = {s.issue_id for s in snapshots if "subgroup_ids" not in s.project_people and s.issue_id}
    groups = project_groups(db, team, db.query(Issue).filter(Issue.id.in_(legacy))) if legacy else {}
    result = {}
    for row in snapshots:
        fields = row.project_people
        if row.issue_id in groups:
            ids = groups[row.issue_id]
            fields = dict(fields, subgroup_ids=ids, subgroup_id=ids[0] if ids else None)
        result[row.backlog_item_id] = ApprovedProject(
            people=People(
                assignee_employee_id=row.assignee_employee_id, assignee_role=row.assignee_role_at_approval,
                developer_employee_id=row.developer_employee_id, customer=row.customer, **fields,
            ),
            priority=row.priority,
        )
    return result


def people_for(item: BacklogItem, sources: dict, roles_by_name=None) -> People:
    """Ручные назначения Discovery важнее унаследованных, затем идут исходные поля Jira."""
    source = sources.get(item.id, item)
    if isinstance(source, ProjectSource):
        record, ids = source.people, source.subgroup_ids
        group = ids[0] if ids and len(ids) == 1 else None
        # Заказчик — свойство проекта: из его карточки в Jira, ручной выбор команды главнее.
        customer = (record.customer if record else None) or item.customer
        if not record:
            return People(customer=customer, subgroup_id=group, subgroup_ids=ids)
        analyst, dev = record.assignee, record.developer
        name = record.assignee_name or (analyst.display_name if analyst else None)
        return People(
            assignee_employee_id=record.assignee_employee_id, assignee_display_name=name,
            assignee_role=analyst.role if analyst else (roles_by_name or {}).get(name),
            assignee_manual=record.assignee_manual,
            developer_employee_id=record.developer_employee_id,
            developer_display_name=dev.display_name if dev else None,
            customer=customer, subgroup_id=group, subgroup_ids=ids,
        )
    if source is None:
        # Команда не выбрана или не участвует: назначений нет, заказчик проекта общий.
        return People(customer=item.customer)
    analyst = developer = customer = source
    if source is not item and item.issue.issue_type in EPICS:
        if item.assignee_manual or not (source.assignee_employee_id or source.issue.assignee_display_name):
            analyst = item
        if item.developer_employee_id:
            developer = item
        # Заказчик Discovery — свой, от парного Delivery берём, только когда своего нет.
        if item.customer:
            customer = item
    name = None
    if not analyst.assignee_manual and analyst.issue:
        name = analyst.issue.assignee_display_name
    if not name and analyst.assignee:
        name = analyst.assignee.display_name
    role = analyst.assignee.role if analyst.assignee else (roles_by_name or {}).get(name)
    dev = developer.developer
    if dev and dev.id == analyst.assignee_employee_id:
        dev = None
    return People(
        assignee_employee_id=analyst.assignee_employee_id, assignee_display_name=name,
        assignee_role=role, assignee_manual=analyst.assignee_manual,
        developer_employee_id=dev.id if dev else None, developer_display_name=dev.display_name if dev else None,
        customer=customer.customer,
        subgroup_id=source.issue.effective_subgroup_id if source.issue else None,
        people_source_key=source.issue.key if source is not item else None,
    )


def project_for_edit(
    db: Session, project: Issue, team: str | None, period: tuple[int, int] | None,
) -> TeamProjectQuarter:
    """Оба экрана меняют одно поле под блокировкой проекта, сохраняя соседние правки."""
    if not project or not team or not _initiative(project) or not _participates(project, team):
        raise HTTPException(409, "Команда не участвует в проекте")
    if not period:
        raise HTTPException(409, "Не выбран квартал проекта")
    previous = project_quarter_rows(db, [project.id], [team], period).populate_existing().one_or_none()
    if previous and (previous.year, previous.quarter) == period:
        return previous
    # Первая правка или включение в план закрепляет весь набор в новом квартале.
    row = TeamProjectQuarter(team=team, project_id=project.id, year=period[0], quarter=period[1])
    if previous:
        row.priority = previous.priority
        row.assignee_employee_id = previous.assignee_employee_id
        row.assignee_name = previous.assignee_name
        row.assignee_manual = previous.assignee_manual
        row.developer_employee_id = previous.developer_employee_id
        row.customer = previous.customer
        row.subgroup_ids = previous.subgroup_ids
    return row


def set_project_person(
    db: Session, project: Issue, team: str | None, period: tuple[int, int] | None,
    field: str, value: str | None, previous: str | None,
) -> None:
    row = project_for_edit(db, project, team, period)
    current = getattr(row, field)
    if field == "customer" and not current:
        # Без ручного выбора экран показывал заказчика из карточки проекта.
        current = db.query(BacklogItem.customer).filter_by(issue_id=project.id, archived_at=None).scalar()
    if current != previous:
        raise HTTPException(409, "Значение уже изменено. Проверьте назначения")
    if field == "customer":
        row.customer = (value or "").strip() or None
    else:
        if value is not None and not db.get(Employee, value):
            raise HTTPException(404, "Сотрудник не найден")
        analyst = field == "assignee_employee_id"
        other = row.developer_employee_id if analyst else row.assignee_employee_id
        if value and value == other:
            raise HTTPException(422, "Один сотрудник не может быть и аналитиком, и разработчиком")
        if analyst:
            row.assignee_employee_id = value
            row.assignee_name = None
            row.assignee_manual = value is not None
        else:
            row.developer_employee_id = value
    db.add(row)


def validate_people(db: Session, item: BacklogItem, patch: dict) -> None:
    """Учитываем и ручные, и унаследованные назначения при проверке двух ролей."""
    stage = item.issue and item.issue.issue_type in EPICS and item.issue.parent_id
    for key in ("assignee_employee_id", "developer_employee_id"):
        eid = patch.get(key)
        if eid is not None and not db.get(Employee, eid):
            raise HTTPException(status_code=404, detail="Employee not found")
    # Один человек не может быть и аналитиком, и разработчиком строки.
    # Проверяем, только когда правят кого-то из них: обновление из Jira могло
    # сделать исполнителя разработчиком — правка приоритета или часов не должна
    # на этом падать.
    if {"assignee_employee_id", "developer_employee_id"} & patch.keys():
        sources = team_sources(db, item.issue.team, [item]) if stage else {}
        people = people_for(item, sources)
        assignee = patch.get("assignee_employee_id", people.assignee_employee_id)
        developer = patch.get("developer_employee_id", people.developer_employee_id)
        if item.id in sources:
            if "assignee_employee_id" in patch and not assignee:
                assignee = sources[item.id].assignee_employee_id
            if "developer_employee_id" in patch and not developer:
                developer = sources[item.id].developer_employee_id
        if assignee and assignee == developer:
            raise HTTPException(
                status_code=422,
                detail="Один сотрудник не может быть и аналитиком, и разработчиком",
            )


def apply_people(db: Session, item: BacklogItem, patch: dict) -> None:
    """Одинаковое сохранение ручного выбора в целевых задачах и сценариях."""
    stage = item.issue and item.issue.issue_type in EPICS and item.issue.parent_id
    if "assignee_employee_id" in patch:
        # Выбор на бэклоге — ручной, как и в сценарии (см. choose_assignee).
        eid = patch["assignee_employee_id"]
        choose_assignee(item, db.get(Employee, eid) if eid else None)
        if stage:
            item.assignee_manual = eid is not None
            item.assignee_jira_account_at_choice = item.issue.assignee_account_id if eid else None
    if "developer_employee_id" in patch:
        item.developer_employee_id = patch["developer_employee_id"]
    if "customer" in patch:
        choose_customer(item, patch["customer"])
