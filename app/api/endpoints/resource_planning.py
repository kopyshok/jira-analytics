"""Resource Planning API — ScheduledBlocks + ResourcePlan + Gantt projection."""

import json as _json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta as _timedelta, timezone
from typing import Dict, List, Literal, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.auth_deps import get_current_user
from app.database import get_db
from app.models import (
    BacklogItem,
    Employee,
    Issue,
    PlanningScenario,
    ResourcePlan,
    ResourcePlanAssignment,
    ResourcePlanWatch,
    Role,
    ScheduledBlock,
    ScheduledBlockEmployee,
    ScheduledBlockRole,
    TeamWorkTypeOverride,
)
from app.models.user import User
from app.models.user_rp_preferences import UserRpPreferences
from app.schemas.assignee_candidates import CandidateGroupOut
from app.services import cross_team_occupancy as cto
from app.services import normed_reserve as nr
from app.services import scheduled_blocks as sb
from app.services import subgroup_shares as ss
from app.services import team_membership as tm
from app.services.assignee_candidates import candidate_groups
from app.services.event_bus import EventBroadcaster, get_event_bus
from app.services.involvement_default_service import (
    PHASE_FIELD,
    effective_for_phase,
    team_defaults,
)
from app.services.personal_settings import personal_for
from app.services.plan_quality_service import PlanQualityService
from app.services.resource_planning_service import (
    ProjectPinConflict,
    ResourceItem,
    ResourcePlanningService,
    WorkGroup,
    _resolve_parallel_count_legacy,
    lock_plan,
    opo_part,
    queue_positions,
    resource_group,
    resource_items,
    work_group_ids,
)

router = APIRouter()


# Правки с рассылкой события — обычные эндпоинты: FastAPI выполняет их в пуле
# потоков, работа с базой не идёт на цикле событий (там она держала бы запросы
# всех остальных пользователей). Событие отправляется без ожидания цикла.
def _announce(bus: EventBroadcaster, *, bookings: bool) -> None:
    """Сообщить всем открытым вкладкам о правке плана: диаграмма, список
    планов и кандидаты в исполнители перечитываются.

    ``bookings`` — поменялись часы людей по дням: тогда перечитываются и
    сценарии — «На бэклог» других команд вычитает брони их опорных планов.
    """
    entities = ["resource_planning", "planning"] if bookings else ["resource_planning"]
    bus.publish_nowait({"type": "entity_changed", "entities": entities})


# ── Schemas ────────────────────────────────────────────────────────────────


class ScheduledBlockCreate(BaseModel):
    team: Optional[str] = None
    role_ids: List[str] = []
    employee_ids: List[str] = []
    start_date: date
    end_date: date
    reason: str
    work_type_id: str


class ScheduledBlockUpdate(BaseModel):
    team: Optional[str] = None
    role_ids: Optional[List[str]] = None
    employee_ids: Optional[List[str]] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    reason: Optional[str] = None
    work_type_id: Optional[str] = None


class BlockNotAppliedOut(BaseModel):
    """Кого период не закрывает в месяце и почему."""

    employee_id: str
    employee_name: str
    month: date  # первое число месяца
    by: str  # "role" | "employee" — чей период того же вида главнее


class ScheduledBlockOut(BaseModel):
    id: str
    team: Optional[str]
    role_ids: List[str]
    employee_ids: List[str]
    start_date: date
    end_date: date
    reason: str
    work_type_id: Optional[str] = None
    # Подписи для списка: вид работ, роли и сотрудники периода.
    work_type_label: Optional[str] = None
    role_labels: List[str] = []
    employee_names: List[str] = []
    # В этих месяцах у этих людей есть период того же вида по роли или лично —
    # он главнее, и этот период их не закрывает (правило приоритета).
    not_applied: List[BlockNotAppliedOut] = []
    created_at: datetime

    model_config = {"from_attributes": True}


WORK_TYPE_REQUIRED = "Выберите вид нормированных работ"


def _check_work_type(db: Session, work_type_id: Optional[str]) -> None:
    """Вид работ периода: есть в справочнике и уменьшает запас на проекты.

    «Прочие / Чужие» и подобные периоду не подходят — 422.
    """
    from app.models import MandatoryWorkType

    wt = db.get(MandatoryWorkType, work_type_id) if work_type_id else None
    if wt is None or not wt.subtracts_from_pool:
        raise HTTPException(422, WORK_TYPE_REQUIRED)


def _blocks_out(db: Session, blocks: Sequence[ScheduledBlock]) -> List[ScheduledBlockOut]:
    """Периоды с подписями: три запроса на любой объём списка — роли,
    сотрудники и виды работ по id. Подписи — в порядке названий."""
    from app.models import Employee, MandatoryWorkType, Role

    def labels(id_col, label_col, ids: set) -> Dict[str, str]:
        if not ids:
            return {}
        return {i: lbl for i, lbl in db.execute(select(id_col, label_col).where(id_col.in_(ids)))}

    role_label = labels(Role.id, Role.label, {r.role_id for b in blocks for r in b.roles})
    emp_name = labels(
        Employee.id, Employee.display_name, {e.employee_id for b in blocks for e in b.employees}
    )
    wt_label = labels(
        MandatoryWorkType.id,
        MandatoryWorkType.label,
        {b.work_type_id for b in blocks if b.work_type_id},
    )
    skipped = sb.not_applied(db, blocks)
    skipped_name = labels(
        Employee.id, Employee.display_name,
        {x.employee_id for xs in skipped.values() for x in xs},
    )
    return [
        ScheduledBlockOut(
            id=b.id,
            team=b.team,
            role_ids=[r.role_id for r in b.roles],
            employee_ids=[e.employee_id for e in b.employees],
            start_date=b.start_date,
            end_date=b.end_date,
            reason=b.reason,
            work_type_id=b.work_type_id,
            work_type_label=wt_label.get(b.work_type_id) if b.work_type_id else None,
            role_labels=sorted(
                role_label[r.role_id] for r in b.roles if r.role_id in role_label
            ),
            employee_names=sorted(
                emp_name[e.employee_id] for e in b.employees if e.employee_id in emp_name
            ),
            not_applied=sorted(
                (
                    BlockNotAppliedOut(
                        employee_id=x.employee_id,
                        employee_name=skipped_name.get(x.employee_id, x.employee_id),
                        month=x.month,
                        by="employee" if x.by_level == sb.EMPLOYEE_LEVEL else "role",
                    )
                    for x in skipped.get(b.id, [])
                ),
                key=lambda x: (x.month, x.employee_name),
            ),
            created_at=b.created_at,
        )
        for b in blocks
    ]


def _parse_daily_hours(daily_hours_json: Optional[str]) -> Optional[Dict[str, float]]:
    """Разобрать JSON-строку daily_hours_json в словарь {date_str: hours}.

    None — раскладки нет (старая строка) или она не читается: только такие
    строки читатели раскладывают «поровну по дням полосы». Пустой словарь —
    фаза не нашла ни одного свободного дня, часов в днях нет.
    """
    if not daily_hours_json:
        return None
    try:
        return _json.loads(daily_hours_json)
    except _json.JSONDecodeError:
        return None


def _daterange(start: date, end: date) -> List[date]:
    """Список календарных дней [start, end] включительно."""
    return [start + _timedelta(days=i) for i in range((end - start).days + 1)]


def _hours_on_day(
    a: ResourcePlanAssignment, day: date, avail_map: Dict[date, float]
) -> float:
    """Часы фазы в день ``day`` — как их видит выравниватель: из раскладки
    планировщика (пустая раскладка — фаза не размещена, ноль); у старой
    строки без раскладки — поровну по рабочим дням полосы (``avail_map`` > 0).
    """
    layout = _parse_daily_hours(a.daily_hours_json)
    if layout is not None:
        return float(layout.get(day.isoformat(), 0.0))
    if not a.start_date or not a.end_date:
        return 0.0
    working = sum(
        1 for d in _daterange(a.start_date, a.end_date) if avail_map.get(d, 0.0) > 0.0
    )
    return float(a.hours_allocated or 0.0) / working if working else 0.0


def _compute_unavailable_days_for_assignment(
    db: Session, a: "ResourcePlanAssignment"
) -> List["UnavailableDay"]:
    """Посчитать недоступные дни для одной фазы (выходные/праздники/отпуска/
    блокировки ОПЭ и заблокированные периоды).

    Использует ту же логику, что и батч-функция в get_gantt, но точечным
    запросом — для случаев, когда нужно вернуть актуальное состояние одного
    назначения (например, после PATCH).
    """
    from app.models import Absence, ProductionCalendarDay
    from app.services.resource_planning_service import PREEMPTING_PHASES

    if not a.start_date or not a.end_date:
        return []

    cal_rows = (
        db.execute(
            select(ProductionCalendarDay).where(
                ProductionCalendarDay.date >= a.start_date,
                ProductionCalendarDay.date <= a.end_date,
            )
        )
        .scalars()
        .all()
    )
    cal_map = {row.date: row.hours for row in cal_rows}

    emp_absences: list = []
    emp_preempts: list = []
    if a.employee_id:
        emp_absences = (
            db.execute(
                select(Absence).where(
                    Absence.employee_id == a.employee_id,
                    Absence.end_date >= a.start_date,
                    Absence.start_date <= a.end_date,
                )
            )
            .scalars()
            .all()
        )
        preempts = (
            db.execute(
                select(ResourcePlanAssignment).where(
                    ResourcePlanAssignment.plan_id == a.plan_id,
                    ResourcePlanAssignment.employee_id == a.employee_id,
                    ResourcePlanAssignment.id != a.id,
                    ResourcePlanAssignment.phase.in_(PREEMPTING_PHASES),
                )
            )
            .scalars()
            .all()
        )
        emp_preempts = [
            (p.id, p.start_date, p.end_date)
            for p in preempts
            if p.start_date
            and p.end_date
            and not (p.end_date < a.start_date or p.start_date > a.end_date)
        ]

    emp_blocked = (
        sb.resolve_blocked_days(db, [a.employee], a.start_date, a.end_date, a.plan.team).get(
            a.employee.id, {}
        )
        if a.employee
        else {}
    )

    out: List[UnavailableDay] = []
    d = a.start_date
    while d <= a.end_date:
        cal_h = cal_map.get(d, None)
        kind: Optional[str] = None
        if cal_h is None:
            if d.weekday() >= 5:
                kind = "weekend"
        else:
            if cal_h == 0:
                kind = "weekend" if d.weekday() >= 5 else "holiday"
        if a.employee_id and any(
            ab.start_date <= d <= ab.end_date for ab in emp_absences
        ):
            kind = "absence"
        if a.phase not in PREEMPTING_PHASES and any(
            ss <= d <= se for _sid, ss, se in emp_preempts
        ):
            kind = "block"
        if kind is None and d in emp_blocked:
            kind = "block"
        if kind:
            out.append(UnavailableDay(date=d, type=kind))
        d += _timedelta(days=1)
    return out


def _assignment_to_out(
    a: "ResourcePlanAssignment",
    *,
    predecessor_ids: Optional[List[str]] = None,
    unavailable_days: Optional[List["UnavailableDay"]] = None,
    chunk_index: Optional[int] = None,
    chunks_total: Optional[int] = None,
    worklog_hours_actual: float = 0.0,
    other_subgroup: bool = False,
    other_subgroup_ranges: Optional[List["DateSpan"]] = None,
    subgroup_id: Optional[WorkGroup] = None,
    context: Optional[ResourceItem] = None,
    queue_position: Optional[int] = None,
) -> "AssignmentOut":
    """Конвертировать ORM-объект ResourcePlanAssignment в AssignmentOut.

    ``subgroup_id`` — группа работы, уже определённая по правилу диаграммы
    (``_plan_subgroups``); без неё — группа самой задачи.
    """
    bi = a.backlog_item
    issue = bi.issue if bi else None
    people = context.people if context else None
    emp = a.employee
    # ponytail: ленивая загрузка родителя — по запросу на проект, не на фазу.
    parent = issue.parent if issue and issue.parent_id else None
    if parent and not (parent.issue_type or "").lower().startswith(("инициатива", "initiative")):
        parent = None
    return AssignmentOut(
        id=a.id,
        backlog_item_id=a.backlog_item_id,
        backlog_item_key=issue.key if issue else None,
        backlog_item_title=bi.title if bi else "",
        project_key=parent.key if parent else None,
        project_title=parent.summary if parent else None,
        phase=a.phase,
        employee_id=a.employee_id,
        employee_name=emp.display_name if emp else None,
        employee_role=emp.role if emp else None,
        part_number=a.part_number,
        opo_part=a.opo_part,
        hours_allocated=a.hours_allocated,
        start_date=a.start_date,
        end_date=a.end_date,
        is_on_critical_path=a.is_on_critical_path,
        slack_days=a.slack_days,
        is_pinned=a.is_pinned,
        pinned_employee=a.pinned_employee,
        pinned_start=a.pinned_start,
        pinned_split=a.pinned_split,
        manual_edit_at=a.manual_edit_at,
        predecessor_ids=predecessor_ids or [],
        unavailable_days=unavailable_days or [],
        scenario_assignee_employee_id=people.assignee_employee_id if people else (bi.assignee_employee_id if bi else None),
        scenario_assignee_name=(
            people.assignee_display_name if people else (bi.assignee.display_name if bi and bi.assignee else None)
        ),
        priority=context.priority if context else (bi.priority if bi else None),
        queue_position=queue_position,
        chunk_index=chunk_index,
        chunks_total=chunks_total,
        out_of_quarter=a.out_of_quarter,
        daily_hours=_parse_daily_hours(a.daily_hours_json),
        worklog_hours_actual=worklog_hours_actual,
        subgroup_id=None if isinstance(subgroup_id, tuple) else subgroup_id
        or (people.subgroup_id if people else getattr(issue, "effective_subgroup_id", None)),
        subgroup_ids=people.subgroup_ids if people else None,
        subgroup_hours=people.subgroup_hours if people else {},
        other_subgroup=other_subgroup,
        other_subgroup_ranges=other_subgroup_ranges or [],
    )


def _plan_subgroups(
    db: Session, plan: ResourcePlan, assignments: Sequence[ResourcePlanAssignment],
    context: Optional[Dict[str, ResourceItem]] = None,
) -> tuple[Dict[str, WorkGroup], Dict[str, List[str]]]:
    """Группы на диаграмме плана команды с делением.

    Возвращает ({assignment_id: группа работы}, {сотрудник: его группы}).

    Группа работы — своя группа задачи, без неё — группа главного исполнителя
    из сценария на опорный день (``ss.work_group`` — то же правило, что у
    планировщика). Группы сотрудника — те, где у него есть доля в дни участия
    в команде внутри квартала плана, по убыванию «доля × дни»; при равенстве —
    в порядке реестра. Команда без деления — оба словаря пустые.
    """
    team = plan.team
    groups = ss.team_subgroups(db, team)
    if not team or not groups:
        return {}, {}
    try:
        q_start, q_end = ResourcePlanningService(db)._quarter_bounds(plan)
    except ValueError:
        # Квартал не разбирается — диаграмма ниже ответит 422.
        return {}, {}
    records = ss.load_team(db, team)
    if context is None:
        context = resource_items(db, plan, list({a.backlog_item for a in assignments if a.backlog_item}))
    work: Dict[str, WorkGroup] = {}
    for a in assignments:
        if a.backlog_item_id not in context:
            continue
        people = context[a.backlog_item_id].people
        gid = resource_group(people, records, q_start, q_end)
        if gid:
            work[a.id] = gid
    order = {gid: i for i, (gid, _) in enumerate(groups)}
    by_employee = {
        eid: sorted(weights, key=lambda g: (-weights[g], order.get(g, len(order))))
        for eid, weights in ss.member_group_weights(
            db, team, records, q_start, q_end
        ).items()
    }
    return work, by_employee


def _other_subgroup_marks(
    db: Session,
    plan: ResourcePlan,
    assignments: Sequence[ResourcePlanAssignment],
    work_groups: Optional[Dict[str, WorkGroup]] = None,
) -> tuple[set[str], Dict[str, List[tuple[date, date]]]]:
    """Где исполнитель работает на группу, в которой у него нет доли.

    Возвращает (назначения целиком вне групп исполнителя,
    {назначение: отрезки дат вне его групп}). Даты режутся по записям
    распределения: перевод посреди назначения даёт отрезок только с даты
    перевода. День деления, когда группа работы — одна из групп человека,
    соседним не считается. «Целиком» — вне групп каждый день, где есть запись.

    Группа работы — по правилу диаграммы (``_plan_subgroups``); ``work_groups``
    передаёт уже посчитанную. Нет ни одной записи распределения на даты
    назначения — метки нет: сравнивать не с чем (например, исполнитель ещё не
    заведён в команду).
    """
    whole: set[str] = set()
    spans: Dict[str, List[tuple[date, date]]] = {}
    if not plan.team or not ss.team_subgroups(db, plan.team):
        return whole, spans
    if work_groups is None:
        work_groups = _plan_subgroups(db, plan, assignments)[0]
    records = ss.load_team(
        db, plan.team, {a.employee_id for a in assignments if a.employee_id}
    )
    for a in assignments:
        group = work_groups.get(a.id)
        recs = records.get(a.employee_id) if a.employee_id else None
        if not group or not recs or not a.start_date or not a.end_date:
            continue
        participants = set(work_group_ids(group))
        segs = ss.segments(recs, a.start_date, a.end_date)
        out: List[tuple[date, date]] = []
        for lo, hi, rec in segs:
            if not participants.isdisjoint(rec.groups):
                continue
            if out and out[-1][1] + _timedelta(days=1) == lo:
                out[-1] = (out[-1][0], hi)
            else:
                out.append((lo, hi))
        if out:
            spans[a.id] = out
            if all(participants.isdisjoint(rec.groups) for _, _, rec in segs):
                whole.add(a.id)
    return whole, spans


def _compute_worklog_hours_actual(
    db: Session,
    assignments: List["ResourcePlanAssignment"],
    team: Optional[str] = None,
) -> Dict[str, float]:
    """Вернуть {assignment_id: часы из Worklog} для окна [start_date..end_date].

    Один батч-запрос группирует worklog часы по (employee_id, issue_id, дата),
    затем питон-сторона раскладывает по assignment'ам. N+1 устранён.
    """
    from datetime import datetime as _dt, timedelta as _td2
    from sqlalchemy import func
    from app.models.worklog import Worklog as _Worklog

    out: Dict[str, float] = {a.id: 0.0 for a in assignments}
    if not assignments:
        return out

    # Собрать кандидатов: assignment'ы с emp + датами + связанной Jira issue.
    # backlog_item уже подгружен (joinedload в /gantt), issue_id берём напрямую.
    valid: list[tuple["ResourcePlanAssignment", str, str]] = []
    emp_ids: set[str] = set()
    issue_ids: set[str] = set()
    for a in assignments:
        bi = getattr(a, "backlog_item", None)
        issue_id = getattr(bi, "issue_id", None) if bi else None
        if (
            a.employee_id and a.start_date and a.end_date and issue_id
        ):
            valid.append((a, a.employee_id, issue_id))
            emp_ids.add(a.employee_id)
            issue_ids.add(issue_id)
    if not valid:
        return out

    # У проекта фаза одна на команду, а работа списывается и на её этапы.
    # Этап со своей строкой старого плана не дублируем под проектом.
    roots = {iid: iid for iid in issue_ids}
    if team:
        from app.services.plan_common import subtree_ids
        from app.services.project_stages import EPICS, _initiative

        projects = {
            iid for a, _, iid in valid
            if a.backlog_item.issue and _initiative(a.backlog_item.issue)
        }
        if projects:
            epics = dict(db.query(Issue.id, Issue.parent_id).filter(
                Issue.parent_id.in_(projects), Issue.team == team,
                Issue.issue_type.in_(EPICS), Issue.id.not_in(issue_ids),
            ).all())
            for epic, subtree in subtree_ids(db, list(epics)).items():
                for iid in subtree:
                    roots.setdefault(iid, epics[epic])

    # Глобальный диапазон, ограничивающий выборку (минимум start, максимум end).
    min_start = min(a.start_date for a, _, _ in valid)
    max_end = max(a.end_date for a, _, _ in valid)
    start_dt = _dt(min_start.year, min_start.month, min_start.day)
    end_dt = _dt(max_end.year, max_end.month, max_end.day) + _td2(days=1)

    # Один SQL: per-day часы для каждой пары (employee, issue).
    started_date = func.date(_Worklog.started_at)
    rows = db.execute(
        select(
            _Worklog.employee_id,
            _Worklog.issue_id,
            started_date.label("d"),
            func.sum(_Worklog.hours).label("h"),
        ).where(
            _Worklog.employee_id.in_(emp_ids),
            _Worklog.issue_id.in_(list(roots)),
            _Worklog.started_at >= start_dt,
            _Worklog.started_at < end_dt,
        ).group_by(_Worklog.employee_id, _Worklog.issue_id, started_date)
    ).all()

    # Index: {(emp_id, issue_id): {date_str: hours}}
    buckets: Dict[tuple[str, str], Dict[str, float]] = {}
    for emp_id, issue_id, d_raw, h in rows:
        d_str = d_raw if isinstance(d_raw, str) else d_raw.isoformat()
        bucket = buckets.setdefault((emp_id, roots[issue_id]), {})
        bucket[d_str] = bucket.get(d_str, 0.0) + float(h or 0.0)

    # Соседние части одной фазы могут делить день у одного сотрудника.
    # Делим факт по плановым часам дня. Если раскладки нет — поровну.
    windows: Dict[tuple[str, str, str], list[tuple[str, float]]] = {}
    for a, emp_id, issue_id in valid:
        bucket = buckets.get((emp_id, issue_id), {})
        if not bucket:
            continue
        daily = _parse_daily_hours(a.daily_hours_json) or {}
        d = a.start_date
        while d <= a.end_date:
            day = d.isoformat()
            if day in bucket:
                windows.setdefault((emp_id, issue_id, day), []).append((a.id, daily.get(day, 0.0)))
            d += _td2(days=1)
    for (emp_id, issue_id, day), parts in windows.items():
        actual = buckets[emp_id, issue_id][day]
        total = sum(hours for _, hours in parts)
        for aid, hours in parts:
            out[aid] += actual * (hours / total if total else 1 / len(parts))
    return out


def _assignment_actual(db: Session, a: ResourcePlanAssignment, team: Optional[str]) -> float:
    """Та же доля факта, что в диаграмме, при запросе одной части."""
    if not a.employee_id or not a.start_date or not a.end_date:
        return 0.0
    parts = db.scalars(select(ResourcePlanAssignment).where(
        ResourcePlanAssignment.plan_id == a.plan_id,
        ResourcePlanAssignment.backlog_item_id == a.backlog_item_id,
        ResourcePlanAssignment.employee_id == a.employee_id,
        ResourcePlanAssignment.end_date >= a.start_date,
        ResourcePlanAssignment.start_date <= a.end_date,
    )).all()
    return _compute_worklog_hours_actual(db, list(parts), team).get(a.id, 0.0)


class ResourcePlanCreate(BaseModel):
    scenario_id: Optional[str] = None
    team: str
    quarter: str
    year: int


class ResourcePlanOut(BaseModel):
    id: str
    scenario_id: Optional[str]
    team: Optional[str]
    quarter: Optional[str]
    year: Optional[int]
    status: str
    computed_at: Optional[datetime]
    created_at: datetime
    parent_plan_id: Optional[str]
    is_baseline: bool
    label: Optional[str]

    model_config = {"from_attributes": True}


class UnavailableDay(BaseModel):
    date: date
    type: str  # weekend | holiday | absence | block


class DateSpan(BaseModel):
    """Отрезок дат, границы включительно."""

    start: date
    end: date


class AssignmentOut(BaseModel):
    id: str
    backlog_item_id: str
    backlog_item_key: Optional[str] = None  # Jira issue key
    backlog_item_title: str
    # Этап проекта: родительская инициатива эпика. Диаграмма собирает этапы под ней.
    project_key: Optional[str] = None
    project_title: Optional[str] = None
    phase: str
    employee_id: Optional[str]
    employee_name: Optional[str]
    employee_role: Optional[str] = None  # для аватарок-цвета
    part_number: int
    # Часть ОПЭ строки: «analyst» / «dev»; пусто — у прочих фаз и старых строк.
    opo_part: Optional[str] = None
    hours_allocated: Optional[float]
    start_date: Optional[date]
    end_date: Optional[date]
    is_on_critical_path: bool
    slack_days: Optional[float]
    is_pinned: bool = False
    pinned_employee: bool = False
    pinned_start: bool = False
    pinned_split: bool = False
    manual_edit_at: Optional[datetime] = None
    predecessor_ids: List[str] = []
    unavailable_days: List[UnavailableDay] = []
    # Исполнитель и приоритет проекта относятся к команде плана.
    scenario_assignee_employee_id: Optional[str] = None
    scenario_assignee_name: Optional[str] = None
    priority: Optional[int] = None
    queue_position: Optional[int] = None
    # Авто-сплит отключён, поля сохранены для обратной совместимости с фронтом.
    chunk_index: Optional[int] = None
    chunks_total: Optional[int] = None
    # Новые поля (Task 10)
    out_of_quarter: bool = False
    daily_hours: Optional[Dict[str, float]] = None  # {"YYYY-MM-DD": hours}
    worklog_hours_actual: float = 0.0  # Task 23 — фактически отработанные часы из Worklog
    # Группа внутри команды, к которой отнесена работа: своя группа задачи, а
    # в выдаче диаграммы без неё — группа главного исполнителя из сценария на
    # опорный день (правило планировщика). Фронт режет график на секции групп.
    subgroup_id: Optional[str] = None
    subgroup_ids: Optional[List[str]] = None
    subgroup_hours: Dict[str, Dict[str, float]] = {}
    # Исполнитель работает на группу, где у него нет доли, во все дни назначения
    # (задача старой группы после перевода или сосед, взятый на подмогу).
    # Заполняется только в выдаче диаграммы; в ответе правки и разборе — всегда false.
    other_subgroup: bool = False
    # Отрезки дат, когда работа идёт на группу вне групп исполнителя: перевод
    # посреди назначения даёт отрезок с даты перевода. При ``other_subgroup``
    # покрывают всё назначение. Только в выдаче диаграммы.
    other_subgroup_ranges: List["DateSpan"] = []

    model_config = {"from_attributes": True}


class DayCoOccupant(BaseModel):
    """Другая фаза того же сотрудника, занявшая часть этого дня."""

    item_key: Optional[str] = None
    phase_label: str
    hours: float


class DailyBreakdownItem(BaseModel):
    date: date
    available_hours: float
    used_hours: float
    status: Literal[
        "work",
        "absence",
        "holiday",
        "weekend",
        "blocked_by_other",
        "blocked",
        "pre_start_idle",
    ]
    blocker_assignment_id: Optional[str] = None
    blocker_item_key: Optional[str] = None
    blocker_phase_label: Optional[str] = None
    absence_reason: Optional[str] = None
    # Причина заблокированного периода (status == "blocked").
    block_reason: Optional[str] = None
    is_pre_start: bool = False
    # Куда ушёл остаток дня: другие фазы того же сотрудника с часами в этот день.
    co_occupants: List[DayCoOccupant] = []


class AbsenceWindowItem(BaseModel):
    date_start: date
    date_end: date
    reason_label: str
    is_holiday: bool = False


# Откуда взята вовлечённость фазы — см. PhaseCalcDetails.involvement_source.
InvolvementSource = Literal["employee", "task", "team"]


class PhaseCalcDetails(BaseModel):
    duration_days_jira: Optional[int] = None
    involvement_pct: Optional[int] = None
    # Откуда взята вовлечённость: "task" — зафиксирована в фазе, "employee" —
    # личная вовлечённость исполнителя на квартал плана, "team" — из
    # справочника команды, None — не задана нигде (считаем как 100%).
    involvement_source: Optional[InvolvementSource] = None
    parallel_count: int = 1
    role_pct: Optional[int] = None
    daily_capacity_hours: float


class HoursSummary(BaseModel):
    total: float
    used: float
    remaining: float
    workdays: int
    blocked_days: int


class ConflictOut(BaseModel):
    id: str
    type: str
    severity: str
    status: str
    backlog_item_id: Optional[str]
    backlog_item_title: Optional[str]
    employee_id: Optional[str]
    employee_name: Optional[str] = None
    assignment_id: Optional[str]
    window_start: Optional[datetime]
    window_end: Optional[datetime]
    metric_value: Optional[float]
    message: str
    created_at: datetime
    updated_at: datetime
    # «Живой» конфликт: считается при чтении диаграммы, в БД не хранится,
    # статус у него не меняется.
    is_live: bool = False

    model_config = {"from_attributes": True}


class InitiativePertOut(BaseModel):
    backlog_item_id: str
    backlog_item_title: str
    most_likely_finish: Optional[date]
    p50_finish: Optional[date]
    p90_finish: Optional[date]
    sigma_days: float
    on_critical_path_only: bool


class DependencyOut(BaseModel):
    id: str
    plan_id: str
    from_item_id: str
    to_item_id: str
    dep_type: str
    lag_days: int
    source: str

    model_config = {"from_attributes": True}


class EmployeeLoadDay(BaseModel):
    date: date
    pct: float
    # Нерабочий день: 'weekend' | 'holiday' | 'absence' | 'out_of_team'
    # ('out_of_team' — день вне периода участия в команде плана).
    # None — рабочий день.
    off: Optional[str] = None
    # Доля ёмкости дня, занятая опорными планами других команд, %.
    ext_pct: float = 0.0
    # Нормированные работы дня: заблокированный период, остаток дня после
    # вовлечённости и доля запаса на свободное время. В % ёмкости и в часах.
    normed_pct: float = 0.0
    normed_hours: float = 0.0
    # Заблокированный день: «причина · вид работ».
    blocked: Optional[str] = None


class NormedTypeHours(BaseModel):
    label: str
    hours: float


class ReserveUseOut(BaseModel):
    """За счёт какого запаса основной команды идут часы человека в других
    командах: вид работ и его запас на роль человека (как в сводке запаса)."""
    team: str
    work_type_id: str
    label: str
    # Часы этого человека в других командах, списанные на этот вид.
    hours: float
    planned_hours: float
    used_hours: float
    remaining_hours: float
    overuse_hours: float


class EmployeeQuarterLoad(BaseModel):
    """Загрузка человека за квартал, часы; одинакова в плане любой команды."""
    capacity_hours: float
    own_hours: float
    other_teams_hours: float
    normed_hours: float
    unplaced_hours: float
    pct: float
    normed_by_type: List[NormedTypeHours] = []
    # Работа в других командах по видам запаса основной команды.
    reserve_use: List[ReserveUseOut] = []
    # Задача другой команды → вид работ, за счёт которого она идёт.
    reserve_items: Dict[str, str] = {}


class ReserveTypeRow(BaseModel):
    work_type_id: str
    label: str
    planned_hours: float
    blocked_hours: float
    other_teams_hours: float
    remaining_hours: float
    overuse_hours: float


class ReserveRoleOut(BaseModel):
    role: str
    role_label: str
    rows: List[ReserveTypeRow]


class OtherTeamWorkOut(BaseModel):
    backlog_item_id: str
    issue_key: Optional[str] = None
    title: str
    team: str
    # Код роли людей команды — как ``ReserveRoleOut.role``: строка
    # «другие команды» роли раскрывается её задачами.
    role: str
    hours: float
    work_type_id: str
    is_manual: bool


class WorkTypeOption(BaseModel):
    id: str
    label: str


class ReserveOut(BaseModel):
    """Запас нормированных работ команды плана на квартал."""
    team: str
    scenario_name: str
    roles: List[ReserveRoleOut]
    other_team_work: List[OtherTeamWorkOut]
    work_types: List[WorkTypeOption]


class TeamMoveOut(BaseModel):
    """Переход сотрудника на границе участия в команде плана внутри квартала."""
    # Для выбывшего — первый день вне команды; для пришедшего — первый день в ней.
    date: date
    # Команда по ту сторону границы; None — ни в одной команде.
    team: Optional[str] = None


class EmployeeLoadOut(BaseModel):
    employee_id: str
    employee_name: Optional[str]
    employee_role: Optional[str] = None
    days: List[EmployeeLoadDay]
    # Границы участия в команде внутри квартала плана. None = участие
    # покрывает соответствующий край квартала целиком.
    member_from: Optional[date] = None
    member_to: Optional[date] = None
    # Куда выбыл (после последнего дня участия) / откуда пришёл (накануне
    # первого). None — участие покрывает этот край квартала.
    left_to: Optional[TeamMoveOut] = None
    joined_from: Optional[TeamMoveOut] = None
    # Привлечён из другой команды: в команде плана не состоял ни дня квартала.
    is_borrowed: bool = False
    borrowed_from: Optional[str] = None
    # Загрузка за квартал с нормированными работами; None — у плана нет года.
    quarter: Optional[EmployeeQuarterLoad] = None


class ExternalBookingOut(BaseModel):
    """Фаза сотрудника плана в опорном плане другой команды."""

    assignment_id: str
    employee_id: str
    employee_name: Optional[str] = None
    team: str
    backlog_item_id: Optional[str] = None
    issue_key: Optional[str] = None
    title: str
    phase: str
    start: date
    end: date
    # {"YYYY-MM-DD": часы} внутри окна диаграммы (квартал + месяц запаса).
    daily_hours: Dict[str, float] = {}
    # Опорный план — черновик сценария (утверждённого у команды нет).
    provisional: bool = False
    # Человек привлечён в ЭТОТ план (в его команде не состоял ни дня квартала).
    employee_is_borrowed: bool = False
    # Бронь-привлечение: команда брони взяла человека не из своего состава.
    is_borrowing: bool = False
    # Дни брони, где этот план тоже занял человека и вместе выходит больше
    # его дня: там техкоманда получает «Пересечение с другой командой».
    overlap_days: List[date] = []


class GanttProjection(BaseModel):
    plan: ResourcePlanOut
    assignments: List[AssignmentOut]
    conflicts: List[ConflictOut]
    pert_projection: List[InitiativePertOut]
    dependencies: List[DependencyOut] = []
    employee_load: List[EmployeeLoadOut] = []
    # Сотрудник команды плана → группы, где у него есть доля в дни участия
    # внутри квартала плана, по убыванию «доля × дни» (при равенстве — порядок
    # реестра). Команда без деления — пусто.
    employee_subgroups: Dict[str, List[str]] = {}
    # Брони людей плана (свои и привлечённые) в опорных планах других команд.
    external_bookings: List[ExternalBookingOut] = []
    # Брони, вычитаемые из доступности плана, изменились после его расчёта:
    # «Планы других команд изменились — нажмите «Распределить»».
    stale_due_to_other_teams: bool = False
    stale_teams: List[str] = []
    # Запас нормированных работ команды плана; None — у команды нет правил.
    reserve: Optional[ReserveOut] = None
    # Счётчики для bulk-reset dropdown'а на фронте: сколько фаз
    # затронет каждый режим сброса. Позволяет дизейблить пункты с 0
    # и показывать «Сбросить закреплённые даты (N)».
    reset_counts: Dict[str, int] = {}


class AssignmentPatch(BaseModel):
    employee_id: Optional[str] = None
    start_date: Optional[date] = None
    # Игнорируется: конец фазы и часы по дням считает планировщик. Поле
    # оставлено, чтобы старые клиенты не получали 422.
    end_date: Optional[date] = None
    hours_allocated: Optional[float] = None
    predecessor_ids: Optional[List[str]] = None
    # None = не указан; True = явно зафиксировать; False = явно снять.
    pinned_start: Optional[bool] = None
    # При смене employee_id фронт сначала запрашивает /preview-employee-change.
    # Если есть пересечения с отпусками или потенциальные перегрузки —
    # фронт показывает модалку «всё равно сохранить?» и при подтверждении
    # ставит force=True, что разрешает применить смену + запустить локальный
    # пересдвиг текущей фазы и leveling на остальных назначениях этого
    # сотрудника в плане.
    force: bool = False


class EmployeeChangePreviewRequest(BaseModel):
    employee_id: str


class EmployeeAbsenceConflict(BaseModel):
    start_date: date
    end_date: date
    reason: Optional[str] = None
    overlap_days: int


class EmployeeOverloadConflict(BaseModel):
    date: date
    other_assignment_id: str
    other_phase: str
    other_backlog_item_key: Optional[str] = None
    other_backlog_item_title: str
    hours_on_day: float


class EmployeeChangePreviewResponse(BaseModel):
    new_employee_id: str
    new_employee_name: Optional[str] = None
    absences: List[EmployeeAbsenceConflict] = []
    overloads: List[EmployeeOverloadConflict] = []
    has_conflicts: bool


class DependencyCreate(BaseModel):
    from_item_id: str
    to_item_id: str
    dep_type: str = "FS"
    lag_days: int = 0


class DependencyPatch(BaseModel):
    dep_type: Optional[str] = None
    lag_days: Optional[int] = None


# ── User RP preferences ─────────────────────────────────────────────────────


class UserRpPrefsSchema(BaseModel):
    hide_weekends: bool = False
    collapsed_initiative_ids: List[str] = []
    view_mode: Optional[str] = None
    show_relay: bool = True
    detail_sections_visible: Dict[str, bool] = {}
    detail_sections_collapsed: Dict[str, bool] = {}
    fill_intensity_pct: int = 50
    fill_contrast_pct: int = 50
    pulse_highlighted_employee: bool = True
    pulse_critical_path: bool = True
    out_of_quarter_months: int = 1
    hide_weekend_stripes_week_mode: bool = True


def _prefs_to_schema(p: UserRpPreferences) -> UserRpPrefsSchema:
    return UserRpPrefsSchema(
        hide_weekends=p.hide_weekends,
        collapsed_initiative_ids=p.collapsed_initiative_ids or [],
        view_mode=p.view_mode,
        show_relay=p.show_relay,
        detail_sections_visible=p.detail_sections_visible or {},
        detail_sections_collapsed=p.detail_sections_collapsed or {},
        fill_intensity_pct=p.fill_intensity_pct,
        fill_contrast_pct=p.fill_contrast_pct,
        pulse_highlighted_employee=p.pulse_highlighted_employee,
        pulse_critical_path=p.pulse_critical_path,
        out_of_quarter_months=p.out_of_quarter_months,
        hide_weekend_stripes_week_mode=p.hide_weekend_stripes_week_mode,
    )


@router.get("/preferences", response_model=UserRpPrefsSchema)
def get_user_rp_preferences(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Per-user настройки страницы /resource-planning."""
    p = db.get(UserRpPreferences, current_user.id)
    if not p:
        return UserRpPrefsSchema()
    return _prefs_to_schema(p)


@router.patch("/preferences", response_model=UserRpPrefsSchema)
def patch_user_rp_preferences(
    payload: UserRpPrefsSchema,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    p = db.get(UserRpPreferences, current_user.id)
    if not p:
        p = UserRpPreferences(user_id=current_user.id)
        db.add(p)
    # Меняем только присланные поля: переключатели шлют по одному полю,
    # остальное не должно сбрасываться к значениям по умолчанию.
    for key, value in payload.model_dump(exclude_unset=True).items():
        if key in ("fill_intensity_pct", "fill_contrast_pct"):
            value = max(0, min(100, value))
        elif key == "out_of_quarter_months":
            value = max(0, min(3, value))
        elif key == "collapsed_initiative_ids":
            value = list(value or [])
        elif key in ("detail_sections_visible", "detail_sections_collapsed"):
            value = dict(value or {})
        setattr(p, key, value)
    db.commit()
    db.refresh(p)
    return _prefs_to_schema(p)


# ── ScheduledBlocks ────────────────────────────────────────────────────────


@router.get("/scheduled-blocks", response_model=List[ScheduledBlockOut])
def list_scheduled_blocks(
    team: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    q = (
        select(ScheduledBlock)
        .options(selectinload(ScheduledBlock.roles), selectinload(ScheduledBlock.employees))
        .order_by(ScheduledBlock.start_date)
    )
    if team:
        q = q.where(ScheduledBlock.team == team)
    return _blocks_out(db, db.execute(q).scalars().all())


# Период меняет загрузку по дням, запас нормированных работ, предупреждения и
# свежесть планов других команд — правки рассылают событие, как правки плана.
@router.post("/scheduled-blocks", response_model=ScheduledBlockOut, status_code=201)
def create_scheduled_block(
    data: ScheduledBlockCreate,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    if data.end_date < data.start_date:
        raise HTTPException(422, "end_date must be >= start_date")
    _check_work_type(db, data.work_type_id)
    block = ScheduledBlock(
        team=data.team,
        start_date=data.start_date,
        end_date=data.end_date,
        reason=data.reason,
        work_type_id=data.work_type_id,
    )
    block.roles = [ScheduledBlockRole(role_id=r) for r in data.role_ids]
    block.employees = [ScheduledBlockEmployee(employee_id=e) for e in data.employee_ids]
    db.add(block)
    db.commit()
    db.refresh(block)
    out = _blocks_out(db, [block])[0]
    _announce(event_bus, bookings=False)
    return out


@router.patch("/scheduled-blocks/{block_id}", response_model=ScheduledBlockOut)
def update_scheduled_block(
    block_id: str,
    data: ScheduledBlockUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    block = db.get(ScheduledBlock, block_id)
    if not block:
        raise HTTPException(404, "ScheduledBlock not found")
    patch = data.model_dump(exclude_unset=True)
    # После правки у периода должен быть вид работ (спека 4.1): сменить можно,
    # снять нельзя, и старый период без вида без него не сохраняется — 422.
    _check_work_type(db, patch.get("work_type_id", block.work_type_id))
    role_ids = patch.pop("role_ids", None)
    employee_ids = patch.pop("employee_ids", None)
    for k, v in patch.items():
        setattr(block, k, v)
    if block.end_date < block.start_date:
        raise HTTPException(422, "end_date must be >= start_date")
    if role_ids is not None:
        block.roles = [ScheduledBlockRole(role_id=r) for r in role_ids]
    if employee_ids is not None:
        block.employees = [ScheduledBlockEmployee(employee_id=e) for e in employee_ids]
    db.commit()
    db.refresh(block)
    out = _blocks_out(db, [block])[0]
    _announce(event_bus, bookings=False)
    return out


@router.delete("/scheduled-blocks/{block_id}", status_code=204)
def delete_scheduled_block(
    block_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    block = db.get(ScheduledBlock, block_id)
    if not block:
        raise HTTPException(404, "ScheduledBlock not found")
    db.delete(block)
    db.commit()
    _announce(event_bus, bookings=False)


# ── Вид работ у задач других команд ────────────────────────────────────────


class WorkTypeOverrideIn(BaseModel):
    team: str
    backlog_item_id: str
    # None — вернуть вид по умолчанию («Технические задачи»).
    work_type_id: Optional[str] = None


@router.put("/work-type-overrides", status_code=204)
def put_work_type_override(
    data: WorkTypeOverrideIn,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Чем команда ``team`` считает работу своих людей над задачей другой
    команды: вид нормированных работ, чей запас она расходует."""
    team = data.team.strip()
    if not team:
        raise HTTPException(422, "Укажите команду")
    if db.get(BacklogItem, data.backlog_item_id) is None:
        raise HTTPException(404, "Задача не найдена")
    if data.work_type_id is not None:
        _check_work_type(db, data.work_type_id)
    row = db.execute(
        select(TeamWorkTypeOverride).where(
            TeamWorkTypeOverride.team == team,
            TeamWorkTypeOverride.backlog_item_id == data.backlog_item_id,
        )
    ).scalar_one_or_none()
    if data.work_type_id is None:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(
            TeamWorkTypeOverride(
                team=team,
                backlog_item_id=data.backlog_item_id,
                work_type_id=data.work_type_id,
            )
        )
    else:
        row.work_type_id = data.work_type_id
    db.commit()
    _announce(event_bus, bookings=False)


# ── ResourcePlans ──────────────────────────────────────────────────────────


@router.get("/resource-plans", response_model=List[ResourcePlanOut])
def list_plans(
    team: Optional[str] = Query(None),
    teams: Optional[str] = Query(None, description="Команды шапки через запятую"),
    include_forks: bool = Query(False),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Список планов. По умолчанию: один план на сценарий (latest), форки скрыты.

    Форки доступны через `include_forks=true` или через явный GET /resource-plans/{id}.
    """
    q = select(ResourcePlan).order_by(ResourcePlan.created_at.desc())
    if team:
        q = q.where(ResourcePlan.team == team)
    teams_list = [t.strip() for t in (teams or "").split(",") if t.strip()]
    if teams_list:
        q = q.where(ResourcePlan.team.in_(teams_list))
    if not include_forks:
        q = q.where(ResourcePlan.parent_plan_id.is_(None))
    rows = db.execute(q).scalars().all()
    if include_forks:
        return rows
    # Дедуп: один план на (scenario_id, team, quarter, year). При коллизии — latest.
    seen: dict = {}
    for p in rows:
        key = (p.scenario_id, p.team, p.quarter, p.year)
        if key not in seen:
            seen[key] = p
    return list(seen.values())


@router.post("/resource-plans", response_model=ResourcePlanOut, status_code=201)
def create_plan(
    data: ResourcePlanCreate,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    if data.scenario_id is not None:
        scenario = db.get(PlanningScenario, data.scenario_id)
        if not scenario:
            raise HTTPException(404, "Сценарий не найден")
        if (
            (scenario.team and scenario.team != data.team)
            or (scenario.year and scenario.year != data.year)
            or (scenario.quarter and cto.quarter_num(scenario.quarter) != cto.quarter_num(data.quarter))
        ):
            raise HTTPException(409, "Команда и квартал плана должны совпадать со сценарием")
    plan = ResourcePlan(**data.model_dump())
    db.add(plan)
    db.commit()
    db.refresh(plan)
    # Новый план может стать опорным для команды — брони других меняются.
    _announce(event_bus, bookings=True)
    return plan


@router.get("/resource-plans/{plan_id}", response_model=ResourcePlanOut)
def get_plan(
    plan_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404, "ResourcePlan not found")
    return plan


@router.delete("/resource-plans/{plan_id}", status_code=204)
def delete_plan(
    plan_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    def work() -> None:
        plan = db.get(ResourcePlan, plan_id)
        if not plan:
            raise HTTPException(404)
        db.delete(plan)
        db.commit()

    work()
    _announce(event_bus, bookings=True)


@router.post("/resource-plans/{plan_id}/compute", response_model=ResourcePlanOut)
def compute_plan(
    plan_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    def work() -> ResourcePlan:
        lock_plan(db, plan_id)
        plan = db.get(ResourcePlan, plan_id)
        if not plan:
            raise HTTPException(404, "ResourcePlan not found")
        plan.status = "computing"
        db.commit()
        svc = ResourcePlanningService(db)
        try:
            svc.compute_schedule(plan_id)
        except Exception as exc:
            # Не оставлять план в `computing` если расчёт упал — иначе UI
            # бесконечно показывает «Считается…» и блокирует кнопку.
            db.rollback()
            plan2 = db.get(ResourcePlan, plan_id)
            if plan2 and plan2.status == "computing":
                plan2.status = "stale"
                db.commit()
            if isinstance(exc, ProjectPinConflict):
                raise HTTPException(409, str(exc)) from exc
            raise
        db.refresh(plan)
        return plan

    plan = work()
    _announce(event_bus, bookings=True)
    return plan


def _compute_pert_projection(plan, assignments, db):
    """PERT P50/P90 finish per initiative based on critical-path phases."""
    from collections import defaultdict
    from datetime import timedelta as _td

    from app.models import BacklogItem
    from app.services.pert_calculator import aggregate_path_pert, p_quantile_finish

    by_item: dict = defaultdict(list)
    for a in assignments:
        if a.is_on_critical_path and a.start_date and a.end_date:
            by_item[a.backlog_item_id].append(a)

    item_ids = list(by_item.keys())
    if not item_ids:
        return []
    items = (
        db.execute(select(BacklogItem).where(BacklogItem.id.in_(item_ids)))
        .scalars()
        .all()
    )
    items_by_id = {i.id: i for i in items}

    result = []
    for item_id, phases_assigns in by_item.items():
        bi = items_by_id.get(item_id)
        if not bi:
            continue
        opt = bi.optimistic_multiplier or 0.7
        pess = bi.pessimistic_multiplier or 1.5
        triples = []
        most_likely_finish = max(a.end_date for a in phases_assigns)
        for a in phases_assigns:
            days = (a.end_date - a.start_date).days + 1
            triples.append((days * opt, float(days), days * pess))
        mean, sigma = aggregate_path_pert(triples)
        first_start = min(a.start_date for a in phases_assigns)
        p50 = first_start + _td(days=int(round(p_quantile_finish(mean, sigma, 0.5))))
        p90 = first_start + _td(days=int(round(p_quantile_finish(mean, sigma, 0.9))))
        result.append(
            InitiativePertOut(
                backlog_item_id=item_id,
                backlog_item_title=bi.title,
                most_likely_finish=most_likely_finish,
                p50_finish=p50,
                p90_finish=p90,
                sigma_days=sigma,
                on_critical_path_only=True,
            )
        )
    return result


# id «живого» конфликта: такие не хранятся в БД и считаются при чтении.
LIVE_CONFLICT_PREFIX = "live:"


def _cross_team_conflicts(
    plan: ResourcePlan,
    assignments_raw: List[ResourcePlanAssignment],
    yielding: set,
    used: Dict[str, Dict[date, float]],
    capacity: Dict[str, Dict[date, float]],
    bookings: List[cto.ExternalBooking],
    emp_names: Dict[str, str],
    base_share: Dict[str, float],
) -> List[ConflictOut]:
    """Пересечение с планами других команд — только у тех, кого этот план
    уступает (``yielding``): привлечённых и тех, у кого команда плана не основная.

    День пересечения: у фазы этого плана есть часы, и вместе с бронями других
    команд и их долей прочих работ (у броней без вовлечённости — долей
    человека ``base_share``) они больше ёмкости дня. Одна запись на фазу; в БД
    не хранится.
    """
    ext_by_emp = cto.occupied_hours(bookings, capacity, base_share)
    teams_on: Dict[tuple, set] = {}
    for b in bookings:
        for d in b.daily_hours:
            teams_on.setdefault((b.employee_id, d), set()).add(b.team)
    stamp = plan.computed_at or plan.created_at

    out: List[ConflictOut] = []
    for eid in sorted(yielding):
        days = set(
            cto.overlap_days(
                used.get(eid, {}), ext_by_emp.get(eid, {}), capacity.get(eid, {})
            )
        )
        if not days:
            continue
        name = emp_names.get(eid) or "Сотрудник"
        for a in assignments_raw:
            if a.employee_id != eid or not a.start_date or not a.end_date:
                continue
            # Без раскладки (старая строка) — все дни полосы; пустая
            # раскладка — фаза не размещена и ни с чем не пересекается.
            own_daily = _parse_daily_hours(a.daily_hours_json)
            a_days = sorted(
                d
                for d in days
                if a.start_date <= d <= a.end_date
                and (own_daily is None or own_daily.get(d.isoformat(), 0.0) > 0)
            )
            if not a_days:
                continue
            teams = sorted(set().union(*(teams_on.get((eid, d), set()) for d in a_days)))
            out.append(
                ConflictOut(
                    id=f"{LIVE_CONFLICT_PREFIX}CROSS_TEAM_OVERLAP:{a.id}",
                    type="CROSS_TEAM_OVERLAP",
                    severity="warning",
                    status="open",
                    backlog_item_id=a.backlog_item_id,
                    backlog_item_title=a.backlog_item.title if a.backlog_item else None,
                    employee_id=eid,
                    employee_name=name,
                    assignment_id=a.id,
                    window_start=datetime.combine(a_days[0], datetime.min.time()),
                    window_end=datetime.combine(a_days[-1], datetime.min.time()),
                    metric_value=float(len(a_days)),
                    message=(
                        f"{name} пересекается с планом {', '.join(teams)} "
                        f"({_format_date_range(a_days[0], a_days[-1])})"
                    ),
                    created_at=stamp,
                    updated_at=stamp,
                    is_live=True,
                )
            )
    return out


def _role_labels(db: Session) -> Dict[str, tuple]:
    """{код роли: (порядок, подпись)} из реестра ролей — одним запросом."""
    return {
        code: (order, label)
        for code, label, order in db.execute(select(Role.code, Role.label, Role.sort_order))
    }


def _role_label(roles: Dict[str, tuple], role: str) -> str:
    return roles[role][1] if role in roles else (role or "Без роли")


def _reserve_out(reserve: nr.TeamReserve, roles: Dict[str, tuple]) -> ReserveOut:
    """Сводка запаса команды плана: роли по порядку реестра, виды — по справочнику."""
    return ReserveOut(
        team=reserve.team,
        scenario_name=reserve.scenario_name,
        roles=[
            ReserveRoleOut(
                role=role,
                role_label=_role_label(roles, role),
                rows=[
                    ReserveTypeRow(
                        work_type_id=r.work_type_id,
                        label=r.label,
                        planned_hours=round(r.planned, 1),
                        blocked_hours=round(r.blocked, 1),
                        other_teams_hours=round(r.other_teams, 1),
                        remaining_hours=round(r.remaining, 1),
                        overuse_hours=round(r.overuse, 1),
                    )
                    for r in rows
                ],
            )
            for role, rows in sorted(
                reserve.roles.items(),
                key=lambda kv: (roles.get(kv[0], (999,))[0], _role_label(roles, kv[0])),
            )
        ],
        other_team_work=[
            OtherTeamWorkOut(
                backlog_item_id=w.backlog_item_id,
                issue_key=w.issue_key,
                title=w.title,
                team=w.team,
                role=w.role,
                hours=round(w.hours, 1),
                work_type_id=w.work_type_id,
                is_manual=w.is_manual,
            )
            for w in reserve.other_team_work
        ],
        work_types=[WorkTypeOption(id=k, label=v) for k, v in reserve.labels.items()],
    )


def _reserve_use(
    reserves: Dict[str, Optional[nr.TeamReserve]], employee_id: str
) -> tuple[List[ReserveUseOut], Dict[str, str]]:
    """Часы человека в других командах по видам запаса его основной команды
    (основная менялась в квартале — по каждой) и задача → вид."""
    uses: List[ReserveUseOut] = []
    items: Dict[str, str] = {}
    for r in reserves.values():
        if r is None or employee_id not in r.people:
            continue
        person = r.people[employee_id]
        role_rows = {x.work_type_id: x for x in r.roles.get(person.role or "", [])}
        for wt, hours in person.other_teams.items():
            row = role_rows.get(wt)
            if row is None:
                continue
            uses.append(ReserveUseOut(
                team=r.team,
                work_type_id=wt,
                label=row.label,
                hours=round(hours, 1),
                planned_hours=round(row.planned, 1),
                used_hours=round(row.used, 1),
                remaining_hours=round(row.remaining, 1),
                overuse_hours=round(row.overuse, 1),
            ))
        items.update(person.other_items)
    return uses, items


# Меньше получаса — округления, не предупреждение.
NORMED_WARNING_MIN_HOURS = 0.5


def _normed_warnings(
    plan: ResourcePlan,
    reserve: nr.TeamReserve,
    loads: Dict[str, nr.PersonLoad],
    names: Dict[str, str],
    roles: Dict[str, tuple],
) -> List[ConflictOut]:
    """Живые предупреждения запаса команды плана: перерасход вида работ роли
    и люди, у которых нормированные работы не вмещаются в квартал."""
    stamp = plan.computed_at or plan.created_at

    def live(
        id_: str, type_: str, value: float, message: str, eid: Optional[str] = None
    ) -> ConflictOut:
        return ConflictOut(
            id=f"{LIVE_CONFLICT_PREFIX}{type_}:{id_}",
            type=type_,
            severity="warning",
            status="open",
            backlog_item_id=None,
            backlog_item_title=None,
            employee_id=eid,
            employee_name=names.get(eid) if eid else None,
            assignment_id=None,
            window_start=None,
            window_end=None,
            metric_value=round(value, 1),
            message=message,
            created_at=stamp,
            updated_at=stamp,
            is_live=True,
        )

    out: List[ConflictOut] = []
    for role, rows in reserve.roles.items():
        for r in rows:
            if r.overuse <= NORMED_WARNING_MIN_HOURS:
                continue
            parts = []
            if r.other_teams > 0:
                parts.append(f"другие команды заняли {r.other_teams:.0f} ч")
            if r.blocked > 0:
                parts.append(f"заблокировано {r.blocked:.0f} ч")
            out.append(live(
                f"{role}:{r.work_type_id}",
                "NORMED_OVERUSE",
                r.overuse,
                f"{_role_label(roles, role)} · {r.label}: заложено {r.planned:.0f} ч, "
                + ", ".join(parts),
            ))
    for eid in sorted(reserve.people):
        load = loads.get(eid)
        if load is None or load.unplaced <= NORMED_WARNING_MIN_HOURS:
            continue
        name = names.get(eid) or "Сотрудник"
        out.append(live(
            eid,
            "NORMED_UNPLACED",
            load.unplaced,
            f"{name}: не вмещается {load.unplaced:.0f} ч нормированных работ",
            eid=eid,
        ))
    return out


def _occupancy_inputs(
    db: Session,
    svc: ResourcePlanningService,
    plan: ResourcePlan,
    employees: list,
    borrowed: set,
    start: date,
    end: date,
) -> tuple[Dict[str, Dict[date, float]], List[cto.ExternalBooking]]:
    """Ёмкость дня (без броней) и брони других команд — одним заходом на всех.

    Для привлечённых (``borrowed``) дни вне команды плана — норма, не простой.
    """
    capacity = svc.build_availability(
        employees, start, end, None, team=plan.team, borrowed=borrowed
    )
    bookings = cto.external_bookings(
        db,
        team=plan.team,
        year=plan.year,
        quarter=cto.quarter_num(plan.quarter),
        employee_ids=[e.id for e in employees],
        start=start,
        end=end,
    )
    return capacity, bookings


def _daily_used(
    assignments_raw: Sequence[ResourcePlanAssignment],
    avail: Dict[str, Dict[date, float]],
) -> Dict[str, Dict[date, float]]:
    """Часы этого плана по дням на каждого сотрудника из ``avail``.

    Берутся из реальной раскладки планировщика. Размазывать hours_allocated по
    длине бара нельзя: планировщик оставляет внутри бара паузы (сотрудник ушёл
    на другую задачу), и равномерное распределение рисует фантомную перегрузку
    в дни, где две соседние фазы формально перекрываются датами.
    """
    used: Dict[str, Dict[date, float]] = {eid: {} for eid in avail}
    for a in assignments_raw:
        if not a.employee_id or not a.start_date or not a.end_date:
            continue
        if a.employee_id not in used:
            continue
        for d, h in _assignment_days(a, avail[a.employee_id]).items():
            used[a.employee_id][d] = used[a.employee_id].get(d, 0.0) + h
    return used


def _assignment_days(
    a: ResourcePlanAssignment, emp_avail: Dict[date, float]
) -> Dict[date, float]:
    """Часы фазы с датами по дням: раскладка планировщика, у старых строк без
    неё — поровну по рабочим дням полосы (``emp_avail`` > 0)."""
    # Пустая раскладка — фаза не размещена: часов в днях нет.
    daily = _parse_daily_hours(a.daily_hours_json)
    if daily is not None:
        out: Dict[date, float] = {}
        for iso, h in daily.items():
            try:
                dd = date.fromisoformat(iso)
            except (TypeError, ValueError):
                continue
            out[dd] = out.get(dd, 0.0) + float(h)
        return out
    # Легаси-бары без раскладки: поровну по рабочим дням бара
    # (по календарным — часы утекают в выходные и день занижается).
    work_days = [
        d
        for d in _daterange(a.start_date, a.end_date)
        if emp_avail.get(d, 0.0) > 0
    ] or _daterange(a.start_date, a.end_date)
    per_day = (a.hours_allocated or 0.0) / len(work_days)
    return {d: per_day for d in work_days}


def _live_conflicts(
    db: Session,
    plan: ResourcePlan,
    assignments_raw: List[ResourcePlanAssignment],
) -> List[ConflictOut]:
    """«Живые» пересечения с планами других команд у тех, кого этот план
    уступает: привлечённых и тех, у кого его команда не основная.

    Тот же расчёт, что у диаграммы, — для остальных читателей конфликтов
    (список, расшифровки). ``assignments_raw`` может быть частью плана:
    пересечения считаются по сотрудникам из неё, и для одного человека
    достаточно всех его фаз. Окно — как у броней диаграммы: квартал + месяц
    запаса. Для назначений нужен подгруженный ``backlog_item``.
    """
    from app.models import Employee

    if not plan.team:
        return []
    svc = ResourcePlanningService(db)
    try:
        q_start, q_end, q_end_ext = svc._quarter_bounds_extended(plan)
    except ValueError:
        return []
    emp_ids = {a.employee_id for a in assignments_raw if a.employee_id}
    if not emp_ids:
        return []
    borrowed = cto.borrowed_ids(db, plan.team, q_start, q_end, emp_ids)
    yielding = borrowed | cto.guest_ids(db, plan.team, q_start, q_end, emp_ids)
    if not yielding:
        return []
    employees = (
        db.execute(
            select(Employee).where(
                Employee.id.in_(list(yielding)),
                Employee.is_active == True,  # noqa: E712
            )
        )
        .scalars()
        .all()
    )
    if not employees:
        return []
    capacity, bookings = _occupancy_inputs(
        db, svc, plan, list(employees), borrowed, q_start, q_end_ext
    )
    return _cross_team_conflicts(
        plan,
        list(assignments_raw),
        yielding,
        _daily_used(assignments_raw, capacity),
        capacity,
        bookings,
        {e.id: e.display_name for e in employees},
        cto.base_other_share(db, employees, plan.year, cto.quarter_num(plan.quarter)),
    )


@dataclass
class _PlanOccupancy:
    """Занятость людей для «Загрузки по дням»: ёмкость дня в плане, брони
    других команд, часы этого плана по дням, фазы плана с вовлечённостью и
    доля дня вне задачи."""

    avail: Dict[str, Dict[date, float]]
    bookings: List[cto.ExternalBooking]
    used: Dict[str, Dict[date, float]]
    own_phases: list
    other_share: Dict[str, Dict[date, float]]


def _plan_occupancy(
    db: Session,
    svc: ResourcePlanningService,
    plan: ResourcePlan,
    employees: list,
    borrowed: set,
    assignments_raw: Sequence[ResourcePlanAssignment],
    start: date,
    end: date,
) -> _PlanOccupancy:
    """Занятость ``employees`` для строк «Загрузки по дням» плана — одним
    заходом на всех: ёмкость и брони (см. `_occupancy_inputs`), часы этого
    плана по дням из раскладки планировщика и доля дня вне задачи по
    вовлечённости фаз дня — этого плана и броней (остаток дня с задачей,
    который берут нормированные работы). Вовлечённость — как у планировщика:
    личная исполнителя главнее."""
    avail, bookings = _occupancy_inputs(db, svc, plan, employees, borrowed, start, end)
    used = _daily_used(assignments_raw, avail)
    inv_defaults = _plan_involvement_defaults(db, plan.id)
    quarter = cto.quarter_num(plan.quarter)
    personal_inv = (
        {
            eid: s.involvement
            for eid, s in personal_for(db, [e.id for e in employees], plan.year, quarter).items()
        }
        if plan.year and quarter
        else {}
    )
    own_phases = [
        (
            a.employee_id,
            effective_for_phase(
                a.backlog_item, a.phase, inv_defaults, personal_inv.get(a.employee_id)
            ),
            _assignment_days(a, avail[a.employee_id]),
        )
        for a in assignments_raw
        if a.employee_id in avail and a.backlog_item is not None and a.start_date and a.end_date
    ]
    other_share = cto.other_work_share(
        own_phases + [(b.employee_id, b.involvement, b.daily_hours) for b in bookings]
    )
    return _PlanOccupancy(avail, bookings, used, own_phases, other_share)


def _quarter_people_loads(
    db: Session,
    svc: ResourcePlanningService,
    plan: ResourcePlan,
    employees: Sequence,
    own: Dict[str, Dict[date, float]],
    other: Dict[str, Dict[date, float]],
    residue: Dict[str, Dict[date, float]],
    membership: Dict[str, list],
) -> tuple[Dict[str, nr.PersonLoad], Dict[str, Optional[nr.TeamReserve]], Dict[str, str]]:
    """Загрузка людей за квартал плана с нормированными работами
    (`normed_reserve.people_loads`). Норма дня — по той же шкале, что ёмкость
    дня в подвале: календарь минус отсутствия, без команды и периодов.
    У плана без года или квартала — пусто."""
    quarter = cto.quarter_num(plan.quarter)
    if not plan.year or not quarter:
        return {}, {}, {}
    q_start, q_end = svc._quarter_bounds(plan)
    return nr.people_loads(
        db,
        list(employees),
        plan.year,
        quarter,
        capacity=svc.build_availability(list(employees), q_start, q_end),
        own=own,
        other_teams=other,
        residue_share=residue,
        membership=membership,
    )


def _employee_load_out(
    e,
    *,
    q_start: date,
    q_end: date,
    avail: Dict[str, Dict[date, float]],
    own: Dict[str, Dict[date, float]],
    other: Dict[str, Dict[date, float]],
    load: Optional[nr.PersonLoad],
    labels: Dict[str, str],
    reserves: Dict[str, Optional[nr.TeamReserve]],
    member_iv: Dict[str, list],
    absences: Sequence,
    cal_map: Dict[date, float],
    membership: Dict[str, list],
    is_borrowed: bool,
    borrowed_from: Optional[str],
) -> EmployeeLoadOut:
    """Строка «Загрузки по дням»: клетки дней квартала (свой слой ``own``,
    другие команды ``other``, нормированные работы, заблокированный день,
    нерабочие дни), границы участия в команде плана и загрузка за квартал."""
    emp_spans = member_iv.get(e.id) or []
    days_out: list[EmployeeLoadDay] = []
    d = q_start
    while d <= q_end:
        av = avail.get(e.id, {}).get(d, 0.0)
        u = own.get(e.id, {}).get(d, 0.0)
        pct = (u / av * 100.0) if av > 0 else 0.0
        ext_h = other.get(e.id, {}).get(d, 0.0)
        ext_pct = (ext_h / av * 100.0) if av > 0 else 0.0
        # Нормированные работы — только в дни, когда человек в плане.
        normed_h = load.normed_by_day.get(d, 0.0) if load and av > 0 else 0.0
        hit = load.blocked.get(d) if load and av > 0 else None
        wt_label = labels.get(hit.work_type_id or "") if hit else None
        blocked_label = (
            (f"{hit.reason} · {wt_label}" if wt_label else hit.reason) if hit else None
        )
        # Признак нерабочего дня (календарь имеет приоритет над отпуском).
        cal_h = cal_map.get(d, None)
        if cal_h is None:
            is_working = d.weekday() < 5
        else:
            is_working = cal_h > 0
        # Дни вне участия в команде плана — не наш ресурс; отмечаем
        # отдельно, приоритетнее отпуска (человека тут просто нет).
        out_of_team = bool(emp_spans) and not tm.day_in_intervals(d, emp_spans)
        if not is_working:
            off = "weekend" if d.weekday() >= 5 else "holiday"
        elif out_of_team:
            off = "out_of_team"
        elif any(ab.start_date <= d <= ab.end_date for ab in absences):
            off = "absence"
        else:
            off = None
        days_out.append(
            EmployeeLoadDay(
                date=d,
                pct=round(pct, 1),
                off=off,
                ext_pct=round(ext_pct, 1),
                normed_pct=round(normed_h / av * 100.0, 1) if av > 0 else 0.0,
                normed_hours=round(normed_h, 2),
                blocked=blocked_label,
            )
        )
        d += _timedelta(days=1)
    iv = member_iv.get(e.id) or []
    member_from = iv[0][0] if iv and iv[0][0] > q_start else None
    # Отрезки отсортированы по началу, но могут вкладываться друг в
    # друга — конец участия = самый поздний конец, а не у последнего.
    iv_end = max((hi for _, hi in iv), default=None)
    member_to = iv_end if iv_end is not None and iv_end < q_end else None
    emp_rows = membership.get(e.id, [])
    left_to = None
    if member_to is not None:
        first_out = member_to + _timedelta(days=1)
        left_to = TeamMoveOut(date=first_out, team=tm.team_on_day(emp_rows, first_out))
    joined_from = None
    if member_from is not None:
        joined_from = TeamMoveOut(
            date=member_from, team=tm.team_on_day(emp_rows, member_from - _timedelta(days=1))
        )
    reserve_use, reserve_items = _reserve_use(reserves, e.id)
    return EmployeeLoadOut(
        employee_id=e.id,
        employee_name=e.display_name,
        employee_role=e.role,
        days=days_out,
        member_from=member_from,
        member_to=member_to,
        left_to=left_to,
        joined_from=joined_from,
        is_borrowed=is_borrowed,
        borrowed_from=borrowed_from,
        quarter=(
            EmployeeQuarterLoad(
                capacity_hours=round(load.capacity, 1),
                own_hours=round(load.own, 1),
                other_teams_hours=round(load.other_teams, 1),
                normed_hours=round(load.normed, 1),
                unplaced_hours=round(load.unplaced, 1),
                pct=round(load.pct, 1),
                normed_by_type=[
                    NormedTypeHours(label=k, hours=round(v, 1))
                    for k, v in sorted(load.normed_by_type.items(), key=lambda kv: -kv[1])
                ],
                reserve_use=reserve_use,
                reserve_items=reserve_items,
            )
            if load
            else None
        ),
    )


@router.get("/resource-plans/{plan_id}/gantt", response_model=GanttProjection)
def get_gantt(
    plan_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404)

    assignments_raw = (
        db.execute(
            select(ResourcePlanAssignment)
            .options(
                joinedload(ResourcePlanAssignment.backlog_item)
                .joinedload(BacklogItem.issue)
            )
            .options(
                joinedload(ResourcePlanAssignment.backlog_item)
                .joinedload(BacklogItem.assignee)
            )
            .options(joinedload(ResourcePlanAssignment.backlog_item).joinedload(BacklogItem.developer))
            .options(joinedload(ResourcePlanAssignment.employee))
            .where(ResourcePlanAssignment.plan_id == plan_id)
            .order_by(ResourcePlanAssignment.start_date)
        )
        .scalars()
        .unique()
        .all()
    )

    # Вычисляем chunks_total per (backlog_item_id, phase): если строк > 1 — это сплит.
    from collections import Counter as _Counter
    from datetime import timedelta as _td

    from app.models import Absence, ProductionCalendarDay
    from app.models.phase_predecessor import PhasePredecessor

    phase_counts: dict[tuple, int] = _Counter(
        (a.backlog_item_id, a.phase) for a in assignments_raw
    )

    # Предшественники по плану.
    pred_rows = (
        db.execute(
            select(PhasePredecessor)
            .join(
                ResourcePlanAssignment,
                PhasePredecessor.successor_assignment_id == ResourcePlanAssignment.id,
            )
            .where(ResourcePlanAssignment.plan_id == plan_id)
        )
        .scalars()
        .all()
    )
    preds_by_succ: dict[str, list[str]] = {}
    for p in pred_rows:
        preds_by_succ.setdefault(p.successor_assignment_id, []).append(
            p.predecessor_assignment_id
        )

    # Календарь и отсутствия для unavailable_days в каждом баре.
    cal_rows = (
        db.execute(select(ProductionCalendarDay)).scalars().all()
    )
    cal_map = {row.date: row.hours for row in cal_rows}

    emp_ids_in_plan = {a.employee_id for a in assignments_raw if a.employee_id}
    absences_by_emp: dict[str, list[Absence]] = {}
    if emp_ids_in_plan:
        absences = (
            db.execute(select(Absence).where(Absence.employee_id.in_(emp_ids_in_plan)))
            .scalars()
            .all()
        )
        for ab in absences:
            absences_by_emp.setdefault(ab.employee_id, []).append(ab)

    # preempt windows per employee: дни занятые preempting-фазами (ОПЭ).
    # Бар обычной фазы того же сотрудника, попадающий в эти дни, получает
    # штриховку "block" — визуальный разрыв при сохранении одной полосы.
    from app.services.resource_planning_service import PREEMPTING_PHASES
    preempt_windows_by_emp: dict[str, list[tuple] ] = {}
    for x in assignments_raw:
        if (
            x.phase in PREEMPTING_PHASES
            and x.employee_id
            and x.start_date
            and x.end_date
        ):
            preempt_windows_by_emp.setdefault(x.employee_id, []).append(
                (x.id, x.start_date, x.end_date)
            )

    # Заблокированные периодами дни исполнителей — те же, что у планировщика.
    starts = [a.start_date for a in assignments_raw if a.start_date]
    ends = [a.end_date for a in assignments_raw if a.end_date]
    blocked_by_emp = (
        sb.resolve_blocked_days(
            db,
            {a.employee.id: a.employee for a in assignments_raw if a.employee}.values(),
            min(starts),
            max(ends),
            plan.team,
        )
        if starts and ends
        else {}
    )

    def _unavailable_days(a: ResourcePlanAssignment) -> list[UnavailableDay]:
        if not a.start_date or not a.end_date:
            return []
        out: list[UnavailableDay] = []
        d = a.start_date
        emp_absences = absences_by_emp.get(a.employee_id, [])
        emp_blocked = blocked_by_emp.get(a.employee_id or "", {})
        emp_preempts = [
            (sid, ss, se) for sid, ss, se in preempt_windows_by_emp.get(a.employee_id, [])
            if sid != a.id and not (se < a.start_date or ss > a.end_date)
        ]
        while d <= a.end_date:
            cal_h = cal_map.get(d, None)
            kind: Optional[str] = None
            if cal_h is None:
                if d.weekday() >= 5:
                    kind = "weekend"
            else:
                if cal_h == 0:
                    kind = "weekend" if d.weekday() >= 5 else "holiday"
            if a.employee_id and any(
                ab.start_date <= d <= ab.end_date for ab in emp_absences
            ):
                kind = "absence"
            # Preempt-overlap: обычная фаза идёт через ОПЭ-день того же сотрудника.
            # ОПЭ-фаза не помечает свои собственные дни как block (sid != a.id выше).
            if a.phase not in PREEMPTING_PHASES and any(
                ss <= d <= se for _sid, ss, se in emp_preempts
            ):
                kind = "block"
            if kind is None and d in emp_blocked:
                kind = "block"
            if kind:
                out.append(UnavailableDay(date=d, type=kind))
            d += _td(days=1)
        return out

    worklog_map = _compute_worklog_hours_actual(db, assignments_raw, plan.team)
    items = list({a.backlog_item for a in assignments_raw if a.backlog_item})
    context = resource_items(db, plan, items)
    queue = queue_positions(db, plan, items, context)
    work_groups, employee_subgroups = _plan_subgroups(db, plan, assignments_raw, context)
    other_whole, other_spans = _other_subgroup_marks(
        db, plan, assignments_raw, work_groups
    )

    assignments = [
        _assignment_to_out(
            a,
            predecessor_ids=preds_by_succ.get(a.id, []),
            unavailable_days=_unavailable_days(a),
            chunk_index=(a.part_number - 1) if phase_counts.get((a.backlog_item_id, a.phase), 1) > 1 else None,
            chunks_total=phase_counts.get((a.backlog_item_id, a.phase)) if phase_counts.get((a.backlog_item_id, a.phase), 1) > 1 else None,
            worklog_hours_actual=worklog_map.get(a.id, 0.0),
            other_subgroup=a.id in other_whole,
            other_subgroup_ranges=[
                DateSpan(start=lo, end=hi) for lo, hi in other_spans.get(a.id, [])
            ],
            subgroup_id=work_groups.get(a.id),
            context=context.get(a.backlog_item_id),
            queue_position=queue.get(a.backlog_item_id),
        )
        for a in assignments_raw
    ]

    # Posuточная нагрузка сотрудников команды плана для тепловой карты.
    external_out: list[ExternalBookingOut] = []
    live_conflicts: list[ConflictOut] = []
    employee_load: list[EmployeeLoadOut] = []
    changed_teams: list[str] = []
    reserve_out: Optional[ReserveOut] = None
    if plan.team:
        from app.models import Employee
        from app.services.resource_planning_service import ResourcePlanningService

        from app.services import team_membership as tm

        svc = ResourcePlanningService(db)
        try:
            q_start, q_end = svc._quarter_bounds(plan)
        except ValueError as e:
            raise HTTPException(422, str(e))
        # Состав — по пересечению участия с кварталом плана: выбывший в
        # середине квартала остаётся строкой, ушедший до его начала — нет.
        member_ids = tm.members_overlapping(db, [plan.team], q_start, q_end)
        member_iv = tm.member_intervals(db, [plan.team], q_start, q_end)
        # Привлечённые — исполнители фаз этого плана, не состоявшие в команде
        # ни дня квартала. Их строки тоже идут в подвал.
        borrowed = {eid for eid in emp_ids_in_plan if eid not in member_iv}
        row_ids = set(member_ids) | borrowed
        plan_employees = (
            db.execute(
                select(Employee).where(
                    Employee.id.in_(list(row_ids)),
                    Employee.is_active == True,  # noqa: E712
                )
            )
            .scalars()
            .all()
            if row_ids
            else []
        )
        if plan_employees:
            # Ёмкость и брони в опорных планах других команд — одним заходом
            # на всех, на окно диаграммы (квартал + месяц запаса). Подвал
            # берёт из них дни квартала, «живые» пересечения — всё окно, как
            # и брони в блоке «Привлечённые».
            q_end_ext = svc._quarter_bounds_extended(plan)[2]
            occ = _plan_occupancy(
                db, svc, plan, list(plan_employees), borrowed, assignments_raw, q_start, q_end_ext
            )
            avail, bookings, used, own_phases = occ.avail, occ.bookings, occ.used, occ.own_phases
            ext_daily = cto.daily_totals(bookings)
            # Периоды участия во всех командах — для «куда выбыл / откуда пришёл»
            # и домашней команды привлечённого; одним запросом на всех, без N+1.
            membership = tm.membership_rows(db, [e.id for e in plan_employees])
            home_team = {
                e.id: (
                    tm.team_on_day(membership.get(e.id, []), q_start)
                    or tm.team_on_day(membership.get(e.id, []), q_end)
                    or e.team
                )
                for e in plan_employees
                if e.id in borrowed
            }
            quarter = cto.quarter_num(plan.quarter)
            # Прочие работы есть каждый рабочий день: в день без задач (и у
            # задач без вовлечённости) — доля человека по справочнику его
            # домашней команды. Нужна отметкам и конфликтам пересечений.
            base_share = cto.base_other_share(db, plan_employees, plan.year, quarter)
            # Заблокированные дни людей плана на всё окно — для отпечатка плана.
            blocked_hits = sb.resolve_blocked_days(
                db, list(plan_employees), q_start, q_end_ext, plan.team
            )
            # Нормированные работы — запас основных команд людей плана, раз на
            # команду (normed_reserve.people_loads): цифры человека не зависят
            # от плана, в котором на него смотрят.
            loads, reserves, labels = _quarter_people_loads(
                db, svc, plan, plan_employees, used, ext_daily, occ.other_share, membership
            )
            for e in plan_employees:
                employee_load.append(_employee_load_out(
                    e,
                    q_start=q_start,
                    q_end=q_end,
                    avail=avail,
                    own=used,
                    other=ext_daily,
                    load=loads.get(e.id),
                    labels=labels,
                    reserves=reserves,
                    member_iv=member_iv,
                    absences=absences_by_emp.get(e.id, []),
                    cal_map=cal_map,
                    membership=membership,
                    is_borrowed=e.id in borrowed,
                    borrowed_from=home_team.get(e.id),
                ))
            names = {e.id: e.display_name for e in plan_employees}
            # Кого этот план уступает другим командам: привлечённых и тех, у
            # кого команда плана не основная. У них пересечение — конфликт.
            yielding = borrowed | {b.employee_id for b in bookings if b.yields_here}
            # Дни, где этот план и брони других команд вместе больше дня
            # человека, — тем же расчётом, что и живой конфликт техкоманды.
            # У остальных своих — только в опорном плане команды: конфликт
            # техкоманды считается по нему, в других планах отметка ложная.
            ref = (
                cto.reference_plans(db, plan.year, quarter).get(plan.team)
                if plan.year and quarter
                else None
            )
            is_reference = ref is not None and ref.plan_id == plan.id
            # Прочие работы добавляются той команде, под которую подстраиваются:
            # у уступающих — брони других команд, у домашней — этот план. Так
            # отметка в домашнем плане совпадает с конфликтом техкоманды.
            occupied = cto.occupied_hours(bookings, avail, base_share)
            own_share = cto.other_work_share(own_phases)
            overlap_by_emp = {
                eid: set(
                    cto.overlap_days(
                        used.get(eid, {}),
                        occupied[eid]
                        if eid in yielding
                        else {
                            d: h
                            + avail.get(eid, {}).get(d, 0.0)
                            * own_share.get(eid, {}).get(d, base_share.get(eid, 0.0))
                            for d, h in days.items()
                        },
                        avail.get(eid, {}),
                    )
                )
                for eid, days in ext_daily.items()
                if is_reference or eid in yielding
            }
            external_out = [
                ExternalBookingOut(
                    assignment_id=b.assignment_id,
                    employee_id=b.employee_id,
                    employee_name=names.get(b.employee_id),
                    team=b.team,
                    backlog_item_id=b.backlog_item_id,
                    issue_key=b.issue_key,
                    title=b.title,
                    phase=b.phase,
                    start=b.start,
                    end=b.end,
                    daily_hours={d.isoformat(): h for d, h in b.daily_hours.items()},
                    provisional=b.provisional,
                    employee_is_borrowed=b.employee_id in borrowed,
                    is_borrowing=b.is_borrowing,
                    overlap_days=sorted(
                        d
                        for d in overlap_by_emp.get(b.employee_id, ())
                        if b.daily_hours.get(d, 0.0) > 0
                    ),
                )
                for b in bookings
            ]
            # План устарел, если вычитаемые из его доступности брони или
            # заблокированные дни основных команд его людей разошлись с
            # учтёнными при расчёте (отпечаток по командам).
            blocked_cells = sb.cells_by_team(blocked_hits, exclude_team=plan.team)
            changed_teams = cto.stale_teams(
                plan.external_fingerprint,
                cto.subtractable(bookings, borrowed),
                plan.computed_at,
                blocked_cells,
            )
            live_conflicts = _cross_team_conflicts(
                plan, list(assignments_raw), yielding, used, avail, bookings, names,
                base_share,
            )
            # Сводка запаса и его предупреждения — для команды плана.
            if plan.team in reserves:
                plan_reserve = reserves[plan.team]
            elif plan.year and quarter:
                plan_reserve = nr.team_reserve(db, plan.team, plan.year, quarter)
            else:
                plan_reserve = None
            if plan_reserve is not None:
                roles = _role_labels(db)
                reserve_out = _reserve_out(plan_reserve, roles)
                live_conflicts += _normed_warnings(plan, plan_reserve, loads, names, roles)

    conflicts = _detect_conflicts(plan, assignments_raw, db) + live_conflicts
    pert_projection = _compute_pert_projection(plan, assignments_raw, db)

    from app.models import PlanItemDependency

    deps_raw = (
        db.execute(
            select(PlanItemDependency).where(PlanItemDependency.plan_id == plan_id)
        )
        .scalars()
        .all()
    )
    deps = [
        DependencyOut(
            id=d.id,
            plan_id=d.plan_id,
            from_item_id=d.from_item_id,
            to_item_id=d.to_item_id,
            dep_type=d.dep_type,
            lag_days=d.lag_days,
            source=d.source,
        )
        for d in deps_raw
    ]

    reset_counts = {
        "pinned_dates": sum(1 for a in assignments_raw if a.pinned_start),
        "pinned_employees": sum(1 for a in assignments_raw if a.pinned_employee),
        "edited_predecessors": sum(
            1 for a in assignments_raw if a.predecessors_user_set
        ),
    }

    return GanttProjection(
        plan=plan,
        assignments=assignments,
        conflicts=conflicts,
        pert_projection=pert_projection,
        dependencies=deps,
        employee_load=employee_load,
        employee_subgroups=employee_subgroups,
        external_bookings=external_out,
        stale_due_to_other_teams=bool(changed_teams),
        stale_teams=changed_teams,
        reserve=reserve_out,
        reset_counts=reset_counts,
    )


# ── Список наблюдения («Наблюдаемые» в «Загрузке по дням») ─────────────────


class WatchMonthFree(BaseModel):
    month: date  # первое число месяца
    hours: float


class WatchRowOut(EmployeeLoadOut):
    """Наблюдаемый: строка «Загрузки по дням» той же формулой, что у людей
    плана. Свой слой — задачи его основной команды (и этого плана), другие
    команды — остальные брони."""
    home_team: Optional[str] = None
    # Свободно за квартал и по месяцам: норма − задачи − нормированные работы.
    free_hours: float = 0.0
    free_by_month: List[WatchMonthFree] = []
    # «Технические задачи» роли человека в запасе основной команды — общий
    # на роль остаток, как в сводке запаса основной. None — запаса нет.
    tech_reserve: Optional[ReserveTypeRow] = None
    # Занят в этом плане.
    in_plan: bool = False


class PlanWatchOut(BaseModel):
    rows: List[WatchRowOut] = []
    # Брони наблюдаемых в опорных планах других команд — для подсказки дня.
    bookings: List[ExternalBookingOut] = []


class PlanWatchAdd(BaseModel):
    employee_ids: List[str] = Field(min_length=1)


def _tech_reserve_row(
    reserves: Dict[str, Optional[nr.TeamReserve]], employee_id: str
) -> tuple[Optional[str], Optional[ReserveTypeRow]]:
    """Основная команда человека (с наибольшей нормой в квартале) и строка
    «Технических задач» его роли в её запасе."""
    own = [
        r for r in reserves.values() if r is not None and employee_id in r.people
    ]
    if not own:
        return None, None
    r = max(own, key=lambda x: x.people[employee_id].norm)
    role = r.people[employee_id].role or ""
    row = next(
        (x for x in r.roles.get(role, []) if x.work_type_id == r.cross_team_work_type_id), None
    )
    if row is None:
        return r.team, None
    return r.team, ReserveTypeRow(
        work_type_id=row.work_type_id,
        label=row.label,
        planned_hours=round(row.planned, 1),
        blocked_hours=round(row.blocked, 1),
        other_teams_hours=round(row.other_teams, 1),
        remaining_hours=round(row.remaining, 1),
        overuse_hours=round(row.overuse, 1),
    )


@router.get("/resource-plans/{plan_id}/watch", response_model=PlanWatchOut)
def get_plan_watch(
    plan_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Наблюдаемые плана: те же слои и загрузка за квартал, что у людей плана
    (`_plan_occupancy` + `normed_reserve.people_loads`; цифры не зависят от
    плана, в котором на человека смотрят), свободно по месяцам квартала и
    остаток «Технических задач» основной команды. Самые свободные сверху.
    Запросов — константа на команду, без N+1."""
    from app.models import Absence, ProductionCalendarDay

    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found")
    ids = list(
        db.execute(
            select(ResourcePlanWatch.employee_id).where(ResourcePlanWatch.plan_id == plan_id)
        ).scalars()
    )
    employees = (
        db.execute(
            select(Employee).where(Employee.id.in_(ids), Employee.is_active == True)  # noqa: E712
        )
        .scalars()
        .all()
        if ids
        else []
    )
    if not plan.team or not employees:
        return PlanWatchOut()
    svc = ResourcePlanningService(db)
    try:
        q_start, q_end, q_end_ext = svc._quarter_bounds_extended(plan)
    except ValueError as e:
        raise HTTPException(422, str(e))
    eids = [e.id for e in employees]
    member_iv = tm.member_intervals(db, [plan.team], q_start, q_end)
    # Не состоят в команде плана — как привлечённые: их день целиком.
    borrowed = {eid for eid in eids if eid not in member_iv}
    assignments_raw = (
        db.execute(
            select(ResourcePlanAssignment)
            .options(joinedload(ResourcePlanAssignment.backlog_item))
            .where(
                ResourcePlanAssignment.plan_id == plan_id,
                ResourcePlanAssignment.employee_id.in_(eids),
            )
        )
        .scalars()
        .unique()
        .all()
    )
    occ = _plan_occupancy(
        db, svc, plan, list(employees), borrowed, assignments_raw, q_start, q_end_ext
    )
    membership = tm.membership_rows(db, eids)
    # Для показа слоёв брони основной команды — её задачи, свой слой (как у
    # людей плана в плане их команды); остальные — другие команды. Сумма дня
    # и раскладка нормированных работ от этого не меняются.
    homes = {eid: cto.home_teams(membership.get(eid, ()), q_start, q_end) for eid in eids}
    own: Dict[str, Dict[date, float]] = {eid: dict(occ.used.get(eid, {})) for eid in eids}
    other: Dict[str, Dict[date, float]] = {eid: {} for eid in eids}
    for b in occ.bookings:
        target = own if b.team in homes[b.employee_id] else other
        days = target[b.employee_id]
        for d, h in b.daily_hours.items():
            days[d] = days.get(d, 0.0) + h
    loads, reserves, labels = _quarter_people_loads(
        db, svc, plan, employees, own, other, occ.other_share, membership
    )
    absences: Dict[str, list] = {}
    for ab in db.execute(
        select(Absence).where(
            Absence.employee_id.in_(eids), Absence.start_date <= q_end, Absence.end_date >= q_start
        )
    ).scalars():
        absences.setdefault(ab.employee_id, []).append(ab)
    cal_map = {
        r.date: r.hours
        for r in db.execute(
            select(ProductionCalendarDay).where(
                ProductionCalendarDay.date >= q_start, ProductionCalendarDay.date <= q_end
            )
        ).scalars()
    }
    months = sorted({date(d.year, d.month, 1) for d in _daterange(q_start, q_end)})
    rows: List[WatchRowOut] = []
    for emp in employees:
        base = _employee_load_out(
            emp,
            q_start=q_start,
            q_end=q_end,
            avail=occ.avail,
            own=own,
            other=other,
            load=loads.get(emp.id),
            labels=labels,
            reserves=reserves,
            member_iv=member_iv,
            absences=absences.get(emp.id, []),
            cal_map=cal_map,
            membership=membership,
            is_borrowed=False,
            borrowed_from=None,
        )
        load = loads.get(emp.id)
        free = load.free_by_day if load else {}
        by_month = [
            WatchMonthFree(
                month=m,
                hours=round(
                    sum(h for d, h in free.items() if (d.year, d.month) == (m.year, m.month)), 1
                ),
            )
            for m in months
        ]
        home_team, tech = _tech_reserve_row(reserves, emp.id)
        rows.append(WatchRowOut(
            **base.model_dump(),
            home_team=home_team or next(iter(sorted(homes[emp.id])), None),
            free_hours=round(sum(free.values()), 1),
            free_by_month=by_month,
            tech_reserve=tech,
            in_plan=any(h > 0 for h in occ.used.get(emp.id, {}).values()),
        ))
    rows.sort(key=lambda r: (-r.free_hours, (r.employee_name or "").lower()))
    names = {e.id: e.display_name for e in employees}
    return PlanWatchOut(
        rows=rows,
        bookings=[
            ExternalBookingOut(
                assignment_id=b.assignment_id,
                employee_id=b.employee_id,
                employee_name=names.get(b.employee_id),
                team=b.team,
                backlog_item_id=b.backlog_item_id,
                issue_key=b.issue_key,
                title=b.title,
                phase=b.phase,
                start=b.start,
                end=b.end,
                daily_hours={d.isoformat(): h for d, h in b.daily_hours.items()},
                provisional=b.provisional,
                employee_is_borrowed=b.employee_id in borrowed,
                is_borrowing=b.is_borrowing,
            )
            for b in occ.bookings
        ],
    )


@router.post("/resource-plans/{plan_id}/watch", status_code=204)
def add_plan_watch(
    plan_id: str,
    data: PlanWatchAdd,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Добавить людей в список наблюдения плана; уже добавленные — без повтора.
    Только активные сотрудники: неизвестный — 404, неактивный — 422."""
    from sqlalchemy.exc import IntegrityError

    if db.get(ResourcePlan, plan_id) is None:
        raise HTTPException(404, "Plan not found")
    ids = list(dict.fromkeys(data.employee_ids))
    active = dict(
        db.execute(select(Employee.id, Employee.is_active).where(Employee.id.in_(ids))).all()
    )
    if len(active) != len(ids):
        raise HTTPException(404, "Сотрудник не найден")
    if not all(active.values()):
        raise HTTPException(422, "Неактивного сотрудника нельзя добавить в наблюдаемые")
    # Пара план + сотрудник уникальна. Если того же человека в эту секунду
    # добавил кто-то ещё, вставка падает целиком — тогда перечитываем, кто уже
    # есть, и добавляем остальных заново, а не теряем их.
    for _attempt in range(3):
        have = set(
            db.execute(
                select(ResourcePlanWatch.employee_id).where(
                    ResourcePlanWatch.plan_id == plan_id, ResourcePlanWatch.employee_id.in_(ids)
                )
            ).scalars()
        )
        for eid in ids:
            if eid not in have:
                db.add(ResourcePlanWatch(plan_id=plan_id, employee_id=eid))
        try:
            db.commit()
            break
        except IntegrityError:
            db.rollback()
    _announce(event_bus, bookings=False)


@router.delete("/resource-plans/{plan_id}/watch/{employee_id}", status_code=204)
def remove_plan_watch(
    plan_id: str,
    employee_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Убрать человека из списка наблюдения плана (нет в списке — ничего)."""
    row = db.execute(
        select(ResourcePlanWatch).where(
            ResourcePlanWatch.plan_id == plan_id, ResourcePlanWatch.employee_id == employee_id
        )
    ).scalar_one_or_none()
    if row is not None:
        db.delete(row)
        db.commit()
    _announce(event_bus, bookings=False)


def _detect_employee_change_conflicts(
    db: Session,
    a: ResourcePlanAssignment,
    new_employee_id: str,
) -> tuple[List["EmployeeAbsenceConflict"], List["EmployeeOverloadConflict"]]:
    """Найти пересечения с отпусками и потенциальные перегрузки в плане.

    Используется и в preview-endpoint (показать модалку), и в PATCH с
    force=False (вернуть 409). Не мутирует.
    """
    from app.models import Absence, AbsenceReason

    if not a.start_date or not a.end_date:
        return [], []

    # 1. Отпуска нового сотрудника в окне фазы
    absences_raw = (
        db.execute(
            select(Absence)
            .options(joinedload(Absence.reason))
            .where(
                Absence.employee_id == new_employee_id,
                Absence.end_date >= a.start_date,
                Absence.start_date <= a.end_date,
            )
        )
        .scalars()
        .all()
    )
    absences_out: List[EmployeeAbsenceConflict] = []
    for ab in absences_raw:
        overlap_start = max(ab.start_date, a.start_date)
        overlap_end = min(ab.end_date, a.end_date)
        overlap_days = (overlap_end - overlap_start).days + 1
        absences_out.append(
            EmployeeAbsenceConflict(
                start_date=ab.start_date,
                end_date=ab.end_date,
                reason=(ab.reason.label if ab.reason else None),
                overlap_days=max(0, overlap_days),
            )
        )

    # 2. Другие назначения этого сотрудника в плане, перекрывающие окно фазы.
    #    Дневная нагрузка > 8ч на одном дне — потенциальная перегрузка.
    overlapping = (
        db.execute(
            select(ResourcePlanAssignment)
            .options(
                joinedload(ResourcePlanAssignment.backlog_item).joinedload(
                    BacklogItem.issue
                )
            )
            .where(
                ResourcePlanAssignment.plan_id == a.plan_id,
                ResourcePlanAssignment.employee_id == new_employee_id,
                ResourcePlanAssignment.id != a.id,
                ResourcePlanAssignment.start_date.is_not(None),
                ResourcePlanAssignment.end_date.is_not(None),
                ResourcePlanAssignment.end_date >= a.start_date,
                ResourcePlanAssignment.start_date <= a.end_date,
            )
        )
        .scalars()
        .all()
    )
    overloads_out: List[EmployeeOverloadConflict] = []
    # Часы фазы-кандидата по дням. Поровну по полосе — только у старых строк
    # без раскладки; пустая раскладка — фаза не размещена, часов в днях нет.
    cand_daily = _parse_daily_hours(a.daily_hours_json)
    if cand_daily is None:
        cand_daily = {}
        if a.hours_allocated and a.start_date and a.end_date:
            days_count = max(1, (a.end_date - a.start_date).days + 1)
            per = a.hours_allocated / days_count
            d = a.start_date
            while d <= a.end_date:
                cand_daily[d.isoformat()] = per
                d += _timedelta(days=1)
    for other in overlapping:
        other_daily = _parse_daily_hours(other.daily_hours_json)
        if other_daily is None:
            other_daily = {}
            if other.hours_allocated and other.start_date and other.end_date:
                days_count = max(1, (other.end_date - other.start_date).days + 1)
                per = other.hours_allocated / days_count
                d = other.start_date
                while d <= other.end_date:
                    other_daily[d.isoformat()] = per
                    d += _timedelta(days=1)
        for d_iso, cand_h in cand_daily.items():
            other_h = other_daily.get(d_iso, 0.0)
            total = cand_h + other_h
            if total > 8.0:
                bi = other.backlog_item
                overloads_out.append(
                    EmployeeOverloadConflict(
                        date=date.fromisoformat(d_iso),
                        other_assignment_id=other.id,
                        other_phase=other.phase,
                        other_backlog_item_key=(
                            bi.issue.key if bi and bi.issue else None
                        ),
                        other_backlog_item_title=(bi.title if bi else ""),
                        hours_on_day=total,
                    )
                )
                # достаточно одного дня на каждое перекрывающее назначение
                break

    return absences_out, overloads_out


def _shift_phase_to_skip_absences(
    db: Session,
    a: ResourcePlanAssignment,
    q_end: date,
) -> bool:
    """Локально сдвинуть фазу за окно отпусков нового сотрудника.

    Простая стратегия: если первый день фазы попадает в отпуск, двигаем
    start_date на день после окончания отпуска, end_date на ту же дельту.
    Возвращает True если сдвиг был применён. Ограничения: не выходим за
    конец квартала (extended); если не помещается — оставляем как есть.
    """
    from app.models import Absence

    if not a.start_date or not a.end_date or not a.employee_id:
        return False

    max_iterations = 12  # защита от бесконечного цикла на странных данных
    shifted = False
    for _ in range(max_iterations):
        absences = (
            db.execute(
                select(Absence).where(
                    Absence.employee_id == a.employee_id,
                    Absence.end_date >= a.start_date,
                    Absence.start_date <= a.end_date,
                )
            )
            .scalars()
            .all()
        )
        # Найти отпуск, перекрывающий start_date или ближайший к нему
        blocking = [ab for ab in absences if ab.start_date <= a.start_date <= ab.end_date]
        if not blocking:
            return shifted
        # Сдвинуть за самый поздний из перекрывающих start_date
        skip_to = max(ab.end_date for ab in blocking) + _timedelta(days=1)
        delta = (skip_to - a.start_date).days
        if delta <= 0:
            return shifted
        new_end = a.end_date + _timedelta(days=delta)
        if new_end > q_end:
            # вылазит за квартал — оставить как есть, пусть пользователь решает
            return shifted
        a.start_date = skip_to
        a.end_date = new_end
        shifted = True
    return shifted


@router.post(
    "/resource-plans/{plan_id}/assignments/{assignment_id}/preview-employee-change",
    response_model=EmployeeChangePreviewResponse,
)
def preview_employee_change(
    plan_id: str,
    assignment_id: str,
    body: EmployeeChangePreviewRequest,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Превью смены сотрудника: показывает отпуска и потенциальные перегрузки.

    Фронт вызывает перед PATCH; если есть конфликты — показывает модалку
    «всё равно сохранить?» и при подтверждении ставит force=True в PATCH.
    """
    from app.models import Employee

    a = db.execute(
        select(ResourcePlanAssignment).where(
            ResourcePlanAssignment.id == assignment_id,
            ResourcePlanAssignment.plan_id == plan_id,
        )
    ).scalar_one_or_none()
    if not a:
        raise HTTPException(404, "Assignment not found")
    new_emp = db.get(Employee, body.employee_id)
    if not new_emp:
        raise HTTPException(404, "Employee not found")

    absences, overloads = _detect_employee_change_conflicts(db, a, body.employee_id)
    return EmployeeChangePreviewResponse(
        new_employee_id=body.employee_id,
        new_employee_name=new_emp.display_name,
        absences=absences,
        overloads=overloads,
        has_conflicts=bool(absences) or bool(overloads),
    )


@router.get(
    "/resource-plans/{plan_id}/assignments/{assignment_id}/candidates",
    response_model=List[CandidateGroupOut],
)
def list_assignment_candidates(
    plan_id: str,
    assignment_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Все, кто в квартале плана состоит в какой-либо команде, тремя группами:
    «Из Jira», «Моя команда», «Другие команды» (общая с выбором исполнителя
    строки сценария функция ``assignee_candidates.candidate_groups``).

    «Из Jira»: для разработки — поле «Разработчик», для остальных фаз —
    исполнитель строки сценария. «Моя команда» — состав команды плана за
    квартал. У каждого — загрузка за квартал плана по всем опорным планам
    команд с нормированными работами его основной команды и свободные часы в
    даты фазы; внутри группы — самые свободные сверху. Сама эта фаза
    кандидата не занимает (иначе нынешний исполнитель выглядит занятым ею).
    Пустые группы не возвращаются.
    """
    from app.services.jira_developer import jira_developers_for_items

    a = db.execute(
        select(ResourcePlanAssignment)
        .options(joinedload(ResourcePlanAssignment.backlog_item))
        .where(
            ResourcePlanAssignment.id == assignment_id,
            ResourcePlanAssignment.plan_id == plan_id,
        )
    ).scalar_one_or_none()
    if not a:
        raise HTTPException(404, "Assignment not found")
    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found")
    try:
        q_start, q_end = ResourcePlanningService(db)._quarter_bounds(plan)
    except ValueError as e:
        raise HTTPException(422, str(e))

    jira_id: Optional[str] = None
    item = a.backlog_item
    if item is not None:
        context = resource_items(db, plan, [item])[item.id]
        if a.phase == "dev":
            source = context.jira_item
            if source:
                jira_id = jira_developers_for_items(db, [source], q_start, q_end).get(source.id)
        else:
            jira_id = context.people.assignee_employee_id
    item_id, phase = a.backlog_item_id, a.phase
    groups = candidate_groups(
        db,
        team=plan.team,
        start=q_start,
        end=q_end,
        year=plan.year,
        quarter=cto.quarter_num(plan.quarter),
        jira_employee_id=jira_id,
        phase_window=(a.start_date, a.end_date) if a.start_date and a.end_date else None,
        skip_booking=lambda b: (
            b.team == plan.team and b.backlog_item_id == item_id and b.phase == phase
        ),
    )
    return [asdict(g) for g in groups]


class InvolvementUpdate(BaseModel):
    """Зафиксировать вовлечённость фазы в процентах (0..100); None — снять фиксацию."""

    involvement_pct: Optional[int] = Field(ge=0, le=100)


_PHASE_INVOLVEMENT_FIELD = {
    "analyst": "involvement_analyst",
    "dev": "involvement_dev",
    "qa": "involvement_qa",
    "opo": "involvement_launch",
}


@router.put("/resource-plans/{plan_id}/assignments/{assignment_id}/involvement")
def set_assignment_involvement(
    plan_id: str,
    assignment_id: str,
    data: InvolvementUpdate,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Зафиксировать вовлечённость фазы (или снять фиксацию) и пересчитать план.

    Фиксация — свойство инициативы (BacklogItem) per-фаза, поэтому правка
    влияет на все планы/сценарии, где задействована эта задача. Без фиксации
    фаза берёт личную настройку исполнителя или справочник команды.
    """
    def work() -> None:
        lock_plan(db, plan_id)
        a = db.execute(
            select(ResourcePlanAssignment).where(
                ResourcePlanAssignment.id == assignment_id,
                ResourcePlanAssignment.plan_id == plan_id,
            )
        ).scalar_one_or_none()
        if not a:
            raise HTTPException(404, "Assignment not found")

        field = _PHASE_INVOLVEMENT_FIELD.get(a.phase)
        if not field:
            raise HTTPException(400, f"Фаза {a.phase} не поддерживает вовлечённость")

        bi = db.get(BacklogItem, a.backlog_item_id)
        if not bi:
            raise HTTPException(404, "Backlog item not found")

        pct = data.involvement_pct
        setattr(bi, field, None if pct is None else pct / 100.0)
        db.flush()
        _recompute_or_rollback(db, plan_id, "reschedule_failed")

    work()
    _announce(event_bus, bookings=True)
    return {"ok": True}


def _rescheduled_row(
    rows: Sequence[ResourcePlanAssignment],
    employee_id: Optional[str],
    part: str,
) -> Optional[ResourcePlanAssignment]:
    """Строка, в которую пересчёт превратил правленую (её id сменился).

    ``rows`` — строки той же задачи, фазы и номера части. У ОПЭ их две — у
    аналитика и у разработчика: нужна та же часть (``part``) у выбранного
    человека, иначе та же часть, иначе строка выбранного человека. Часть —
    сохранённая у строки, у старых строк — по роли исполнителя. У остальных
    фаз строка одна.
    """

    def part_of(r: ResourcePlanAssignment) -> str:
        return r.opo_part or opo_part(r.employee.role if r.employee else None)

    for match in (
        [r for r in rows if r.employee_id == employee_id and part_of(r) == part],
        [r for r in rows if part_of(r) == part],
        [r for r in rows if r.employee_id == employee_id],
    ):
        if match:
            return match[0]
    return rows[0] if len(rows) == 1 else None


@router.patch(
    "/resource-plans/{plan_id}/assignments/{assignment_id}",
    response_model=AssignmentOut,
)
def patch_assignment(
    plan_id: str,
    assignment_id: str,
    data: AssignmentPatch,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    def work() -> AssignmentOut:
        lock_plan(db, plan_id)
        a = db.execute(
            select(ResourcePlanAssignment)
            .options(
                joinedload(ResourcePlanAssignment.backlog_item).joinedload(BacklogItem.issue)
            )
            .options(joinedload(ResourcePlanAssignment.employee))
            .where(
                ResourcePlanAssignment.id == assignment_id,
                ResourcePlanAssignment.plan_id == plan_id,
            )
        ).scalar_one_or_none()
        if not a:
            raise HTTPException(404, "Assignment not found")

        patch = data.model_dump(exclude_unset=True)

        # predecessor_ids — отдельная ветка с проверкой цикла, не пишется в Assignment
        new_predecessor_ids = patch.pop("predecessor_ids", None)
        # force — флаг подтверждения смены сотрудника при наличии конфликтов.
        # Не атрибут модели, обрабатываем отдельно.
        force = bool(patch.pop("force", False))

        # При смене сотрудника без force — проверить конфликты и вернуть 409.
        if (
            "employee_id" in patch
            and patch["employee_id"]
            and patch["employee_id"] != a.employee_id
            and not force
        ):
            absences, overloads = _detect_employee_change_conflicts(
                db, a, patch["employee_id"]
            )
            if absences or overloads:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "employee_change_conflicts",
                        "message": "Новый сотрудник недоступен в окне фазы. Используйте force=true для подтверждения.",
                        "absences": [ab.model_dump(mode="json") for ab in absences],
                        "overloads": [o.model_dump(mode="json") for o in overloads],
                    },
                )

        # No-op фильтр: start_date в патче равен текущему — не считаем это
        # явным пином. Иначе повторная отправка формы плодит фантомные пины и
        # двигает end_date с дельтой=0.
        start_date_is_noop = (
            "start_date" in patch
            and patch.get("start_date") == a.start_date
        )
        if start_date_is_noop:
            patch.pop("start_date", None)

        # Force-employee + start_date в одном PATCH несовместимы: pinned_start=True
        # ставится ДО compute_schedule, а ему передаётся новая дата без правильного
        # пересчёта pre-deduct'а. Защитный 422 — пусть UI шлёт двумя запросами
        # (сначала смена сотрудника + пересчёт, потом ручная дата).
        if (
            force
            and "employee_id" in patch
            and "start_date" in patch
            and patch.get("start_date") != a.start_date
        ):
            raise HTTPException(
                422,
                "force=true смена сотрудника не сочетается с ручной датой "
                "в одном PATCH — сначала закрепи сотрудника, потом дату.",
            )

        # Конец фазы и часы по дням считает планировщик: перетаскивание задаёт
        # только начало, присланный конец не используется.
        patch.pop("end_date", None)
        start_changed = "start_date" in patch

        # Явный выбор сотрудника — закрепить назначение. Строка ОПЭ остаётся
        # на своей части, кого бы ни выбрали; у старой строки без сохранённой
        # части она узнаётся по прежнему исполнителю.
        if "employee_id" in patch:
            if a.phase == "opo" and a.opo_part is None:
                a.opo_part = opo_part(a.employee.role if a.employee else None)
            a.pinned_employee = True
            a.manual_edit_at = datetime.utcnow()

        # Явный pinned_start в payload имеет приоритет.
        # pop() ДО цикла setattr — иначе цикл перепишет a.pinned_start значением
        # из patch (или упадёт на мутации dict во время итерации).
        explicit_pin = patch.pop("pinned_start", None)
        if explicit_pin is not None:
            a.pinned_start = bool(explicit_pin)
            a.manual_edit_at = datetime.utcnow()
        elif start_changed:
            # Drag / любое изменение даты без явного pinned_start = фиксация
            # (UI ставит pin неявно через перемещение бара).
            a.pinned_start = True
            a.manual_edit_at = datetime.utcnow()

        for k, v in patch.items():
            setattr(a, k, v)

        if new_predecessor_ids is not None:
            # Пометить, что пользователь явно отредактировал список
            # предшественников. _ensure_default_predecessors не будет
            # перевосстанавливать дефолтную цепочку для этой инициативы.
            a.predecessors_user_set = True
            # Атомарно заменить весь набор: цикл проверяется по полному
            # prospective edge-set ДО любой вставки/удаления. При цикле БД не
            # меняется (раньше per-call commit оставлял половину рёбер).
            try:
                ResourcePlanningService(db).set_predecessors(
                    successor_id=a.id, predecessor_ids=list(new_predecessor_ids)
                )
            except ValueError as e:
                raise HTTPException(400, f"cycle: {e}")
            a.manual_edit_at = datetime.utcnow()

        plan = db.get(ResourcePlan, plan_id)
        if plan:
            plan.status = "stale"

        # Смена сотрудника или даты начала — полный пересчёт плана.
        # pinned_employee / pinned_start сохраняют выбор; часы закреплённой
        # фазы раскладываются с её даты по свободным дням, остальные фазы
        # сдвигаются, чтобы разрулить перегрузки, обойти отпуска и не упасть
        # на выходные/праздники исполнителя.
        if ("employee_id" in patch or start_changed) and plan:
            # Запомнить логический ключ ДО compute: employee-only pinned rows
            # удаляются и пересоздаются с новым id, поэтому после пересчёта
            # ищем по (backlog_item_id, phase, part_number) и исполнителю.
            from app.models import Employee

            target_item_id = a.backlog_item_id
            target_phase = a.phase
            target_part_number = a.part_number
            target_employee_id = a.employee_id
            target_emp = db.get(Employee, a.employee_id) if a.employee_id else None
            target_part = a.opo_part or opo_part(
                target_emp.role if target_emp else None
            )
            db.flush()  # зафиксировать pinned_employee + новый employee_id
            _recompute_or_rollback(db, plan_id, "reschedule_failed")
            # compute_schedule сам коммитит. Строка, закреплённая по дате,
            # сохраняет id; employee-only-pin строка пересоздаётся — её ищем по
            # логическому ключу. По ключу нельзя искать сразу: у ОПЭ две части
            # с одним номером.
            reread = (
                select(ResourcePlanAssignment)
                .options(
                    joinedload(ResourcePlanAssignment.backlog_item).joinedload(
                        BacklogItem.issue
                    )
                )
                .options(joinedload(ResourcePlanAssignment.employee))
                .where(ResourcePlanAssignment.plan_id == plan_id)
            )
            a = db.execute(
                reread.where(ResourcePlanAssignment.id == assignment_id)
            ).scalar_one_or_none() or _rescheduled_row(
                db.execute(
                    reread.where(
                        ResourcePlanAssignment.backlog_item_id == target_item_id,
                        ResourcePlanAssignment.phase == target_phase,
                        ResourcePlanAssignment.part_number == target_part_number,
                    )
                )
                .scalars()
                .all(),
                target_employee_id,
                target_part,
            )
            if not a:
                raise HTTPException(404, "Assignment vanished after reschedule")

        # Снимок до commit, чтобы ответ не расходился с полной диаграммой.
        from app.models.phase_predecessor import PhasePredecessor

        predecessor_ids = db.scalars(
            select(PhasePredecessor.predecessor_assignment_id).where(
                PhasePredecessor.successor_assignment_id == a.id
            )
        ).all()
        context = resource_items(db, plan, [a.backlog_item])[a.backlog_item_id]
        result = _assignment_to_out(
            a, context=context, predecessor_ids=list(predecessor_ids),
            unavailable_days=_compute_unavailable_days_for_assignment(db, a),
            worklog_hours_actual=_assignment_actual(db, a, plan.team),
        )
        db.commit()
        return result

    out = work()
    _announce(event_bus, bookings=True)
    return out


class SplitRequest(BaseModel):
    parts: List[float]
    cascade: bool = True


def _assignment_to_dict(a: ResourcePlanAssignment) -> dict:
    return {
        "id": a.id,
        "plan_id": a.plan_id,
        "backlog_item_id": a.backlog_item_id,
        "phase": a.phase,
        "employee_id": a.employee_id,
        "part_number": a.part_number,
        "hours_allocated": a.hours_allocated,
        "start_date": a.start_date.isoformat() if a.start_date else None,
        "end_date": a.end_date.isoformat() if a.end_date else None,
        "pinned_employee": a.pinned_employee,
        "pinned_start": a.pinned_start,
        "pinned_split": a.pinned_split,
        "is_pinned": a.is_pinned,
        "manual_edit_at": (
            a.manual_edit_at.isoformat() if a.manual_edit_at else None
        ),
    }


@router.post(
    "/resource-plans/{plan_id}/assignments/{assignment_id}/split",
)
def split_assignment(
    plan_id: str,
    assignment_id: str,
    payload: SplitRequest,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    def work() -> dict:
        a = db.get(ResourcePlanAssignment, assignment_id)
        if not a or a.plan_id != plan_id:
            raise HTTPException(404, "Assignment not found")
        svc = ResourcePlanningService(db)
        try:
            parts, cascaded = svc.split_assignment(
                assignment_id, payload.parts, payload.cascade
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {
            "parts": [_assignment_to_dict(p) for p in parts],
            "cascaded": [_assignment_to_dict(c) for c in cascaded],
        }

    result = work()
    _announce(event_bus, bookings=True)
    return result


@router.post(
    "/resource-plans/{plan_id}/assignments/{assignment_id}/merge",
)
def merge_assignment(
    plan_id: str,
    assignment_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    def work() -> dict:
        a = db.get(ResourcePlanAssignment, assignment_id)
        if not a or a.plan_id != plan_id:
            raise HTTPException(404, "Assignment not found")
        svc = ResourcePlanningService(db)
        try:
            merged = svc.merge_assignment(assignment_id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"assignment": _assignment_to_dict(merged)}

    result = work()
    _announce(event_bus, bookings=True)
    return result


@router.delete(
    "/resource-plans/{plan_id}/assignments/{assignment_id}/manual-edit",
)
def clear_manual_edits(
    plan_id: str,
    assignment_id: str,
    flags: Optional[str] = Query(
        None,
        description=(
            "Comma-separated list: start|employee|split. Omit → clear all "
            "(back-compat). E.g. flags=start clears only date pin."
        ),
    ),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    a = db.get(ResourcePlanAssignment, assignment_id)
    if not a or a.plan_id != plan_id:
        raise HTTPException(404, "Assignment not found")
    requested = (
        {p.strip() for p in flags.split(",") if p.strip()}
        if flags
        else {"start", "employee", "split"}
    )
    unknown = requested - {"start", "employee", "split"}
    if unknown:
        raise HTTPException(
            422, f"unknown flag(s): {','.join(sorted(unknown))}"
        )
    if "start" in requested:
        a.pinned_start = False
    if "employee" in requested:
        a.pinned_employee = False
    if "split" in requested:
        a.pinned_split = False
    if not (a.pinned_start or a.pinned_employee or a.pinned_split):
        a.manual_edit_at = None
    plan = db.get(ResourcePlan, plan_id)
    if plan:
        plan.status = "stale"
    db.commit()
    db.refresh(a)
    # Сняты только отметки закрепления — часы и даты прежние до пересчёта.
    _announce(event_bus, bookings=False)
    return {"assignment": _assignment_to_dict(a)}


def _recompute_or_rollback(db: Session, plan_id: str, code: str) -> None:
    """Пересчитать план в одной транзакции с только что сделанными правками.

    Правки вызывающего кода должны быть лишь сброшены в сессию (flush), не
    закоммичены: ``compute_schedule`` коммитит всё разом в конце. Любая ошибка
    пересчёта откатывает и правки, и частичный расчёт — план остаётся ровно
    таким, каким был до запроса. ``ValueError`` превращается в 409 с ``code``.
    """
    try:
        ResourcePlanningService(db).compute_schedule(plan_id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(409, f"{code}: {e}")
    except Exception:
        db.rollback()
        raise


class BulkClearPayload(BaseModel):
    mode: Literal["dates", "employees", "predecessors", "all"]


@router.post("/resource-plans/{plan_id}/bulk-clear")
def bulk_clear_manual_edits(
    plan_id: str,
    payload: BulkClearPayload,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Снять ручные правки сразу со ВСЕХ назначений плана.

    Режимы:
    - ``dates``: снять `pinned_start` у всех закреплённых фаз.
    - ``employees``: снять `pinned_employee` у всех закреплённых фаз.
    - ``predecessors``: удалить ребра `PhasePredecessor` к фазам, у которых
      `predecessors_user_set=True`, и снять сам флаг.
    - ``all``: всё вышеперечисленное + `pinned_split=False`,
      `daily_hours_json=None`, `manual_edit_at=None`.

    После очистки переводит план в `stale` и запускает `compute_schedule`,
    чтобы UI сразу видел свежее состояние.

    `cleared_count` — число затронутых назначений (с дедупликацией). Строка,
    у которой в режиме `all` были одновременно сняты `pinned_start` и
    `pinned_employee`, считается за 1, а не за 2. Тост на фронте должен
    говорить «фазы сброшены», а не «правки очищены».
    """
    from app.models import PhasePredecessor

    def work() -> dict:
        lock_plan(db, plan_id)
        plan = db.get(ResourcePlan, plan_id)
        if not plan:
            raise HTTPException(404, "ResourcePlan not found")

        assignments = (
            db.query(ResourcePlanAssignment)
            .filter(ResourcePlanAssignment.plan_id == plan_id)
            .all()
        )

        mode = payload.mode
        touched: set[str] = set()

        if mode in ("dates", "all"):
            for a in assignments:
                if a.pinned_start:
                    a.pinned_start = False
                    touched.add(a.id)

        if mode in ("employees", "all"):
            for a in assignments:
                if a.pinned_employee:
                    a.pinned_employee = False
                    touched.add(a.id)

        if mode in ("predecessors", "all"):
            successor_ids_user_set = [
                a.id for a in assignments if a.predecessors_user_set
            ]
            if successor_ids_user_set:
                # synchronize_session=False is safe here: compute_schedule re-queries
                # PhasePredecessor from scratch via _snapshot_predecessors, so the stale
                # session cache is never read again.
                db.query(PhasePredecessor).filter(
                    PhasePredecessor.successor_assignment_id.in_(
                        successor_ids_user_set
                    )
                ).delete(synchronize_session=False)
            for a in assignments:
                if a.predecessors_user_set:
                    a.predecessors_user_set = False
                    touched.add(a.id)

        if mode == "all":
            for a in assignments:
                changed = False
                if a.pinned_split:
                    a.pinned_split = False
                    changed = True
                if a.daily_hours_json is not None:
                    a.daily_hours_json = None
                    changed = True
                if a.manual_edit_at is not None:
                    a.manual_edit_at = None
                    changed = True
                if changed:
                    touched.add(a.id)

        plan.status = "stale"
        # Без commit: снятие правок и пересчёт — одна транзакция. Если пересчёт
        # упадёт, ручные правки вернутся на место.
        db.flush()
        _recompute_or_rollback(db, plan_id, "recompute_failed")
        return {"cleared_count": len(touched), "mode": mode}

    result = work()
    _announce(event_bus, bookings=True)
    return result


def _detect_conflicts(plan, assignments, db):
    """Read persistent conflicts from DB. Detection runs in compute_schedule."""
    from app.models import BacklogItem, Employee, PlanConflict

    rows = (
        db.execute(select(PlanConflict).where(PlanConflict.plan_id == plan.id))
        .scalars()
        .all()
    )

    item_ids = {r.backlog_item_id for r in rows if r.backlog_item_id}
    titles: dict = {}
    if item_ids:
        bi_rows = (
            db.execute(select(BacklogItem).where(BacklogItem.id.in_(item_ids)))
            .scalars()
            .all()
        )
        titles = {b.id: b.title for b in bi_rows}

    emp_ids = {r.employee_id for r in rows if r.employee_id}
    emp_names: dict = {}
    if emp_ids:
        emp_rows = (
            db.execute(select(Employee).where(Employee.id.in_(emp_ids)))
            .scalars()
            .all()
        )
        emp_names = {e.id: e.display_name or e.id for e in emp_rows}

    return [
        ConflictOut(
            id=r.id,
            type=r.type,
            severity=r.severity,
            status=r.status,
            backlog_item_id=r.backlog_item_id,
            backlog_item_title=titles.get(r.backlog_item_id)
            if r.backlog_item_id
            else None,
            employee_id=r.employee_id,
            employee_name=emp_names.get(r.employee_id) if r.employee_id else None,
            assignment_id=r.assignment_id,
            window_start=r.window_start,
            window_end=r.window_end,
            metric_value=r.metric_value,
            message=r.message,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.get("/resource-plans/{plan_id}/conflicts")
def list_conflicts(
    plan_id: str,
    group_by: str = Query("item", pattern="^(item|employee|type)$"),
    severity: Optional[str] = None,
    status: str = "active",
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Сгруппированные конфликты плана для конфликт-панели.

    `status='active'` — open + acknowledged; `'all'` — включая muted/resolved;
    либо явный статус (`open`, `muted`, ...).
    `group_by='item'` — по инициативам; `'employee'` — по сотрудникам;
    `'type'` — по типу конфликта.
    Вместе с сохранёнными — «живые» пересечения с планами других команд
    (`is_live=true`, статус всегда `open`).
    """
    from app.models import BacklogItem, Employee, PlanConflict

    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found")

    q = select(PlanConflict).where(PlanConflict.plan_id == plan_id)
    if severity:
        q = q.where(PlanConflict.severity == severity)
    if status == "active":
        q = q.where(PlanConflict.status.in_(["open", "acknowledged"]))
    elif status != "all":
        q = q.where(PlanConflict.status == status)
    # Порядок внутри групп не зависит от того, как строки легли в базу.
    q = q.order_by(PlanConflict.type, PlanConflict.detection_key)
    rows = db.execute(q).scalars().all()

    live: List[ConflictOut] = []
    if status in ("active", "all", "open"):
        plan_rows = (
            db.execute(
                select(ResourcePlanAssignment)
                .options(joinedload(ResourcePlanAssignment.backlog_item))
                .where(ResourcePlanAssignment.plan_id == plan_id)
            )
            .scalars()
            .unique()
            .all()
        )
        live = [
            c
            for c in _live_conflicts(db, plan, list(plan_rows))
            if not severity or c.severity == severity
        ]

    if not rows and not live:
        return {"groups": []}

    item_titles: dict[str, str] = {}
    item_ids = {r.backlog_item_id for r in rows if r.backlog_item_id}
    if item_ids:
        for b in db.execute(
            select(BacklogItem).where(BacklogItem.id.in_(item_ids))
        ).scalars():
            item_titles[b.id] = b.title

    employee_names: dict[str, str] = {}
    emp_ids = {r.employee_id for r in rows if r.employee_id}
    if emp_ids:
        for e in db.execute(
            select(Employee).where(Employee.id.in_(emp_ids))
        ).scalars():
            employee_names[e.id] = e.display_name or e.id

    def _to_payload(r) -> dict:
        return {
            "id": r.id,
            "type": r.type,
            "severity": r.severity,
            "status": r.status,
            "backlog_item_id": r.backlog_item_id,
            "backlog_item_title": item_titles.get(r.backlog_item_id)
            if r.backlog_item_id
            else None,
            "employee_id": r.employee_id,
            "employee_name": employee_names.get(r.employee_id)
            if r.employee_id
            else None,
            "assignment_id": r.assignment_id,
            "window_start": r.window_start.isoformat() if r.window_start else None,
            "window_end": r.window_end.isoformat() if r.window_end else None,
            "metric_value": r.metric_value,
            "message": r.message,
            "is_live": False,
        }

    grouped: dict[tuple, list[dict]] = {}
    for r in rows:
        if group_by == "item":
            key = (r.backlog_item_id, item_titles.get(r.backlog_item_id) or "—")
        elif group_by == "employee":
            key = (r.employee_id, employee_names.get(r.employee_id) or "—")
        else:
            key = (r.type, r.type)
        grouped.setdefault(key, []).append(_to_payload(r))
    for c in live:
        if group_by == "item":
            key = (c.backlog_item_id, c.backlog_item_title or "—")
        elif group_by == "employee":
            key = (c.employee_id, c.employee_name or "—")
        else:
            key = (c.type, c.type)
        grouped.setdefault(key, []).append(
            c.model_dump(
                mode="json",
                exclude={"created_at", "updated_at"},
            )
        )

    groups = [
        {"key": k[0], "label": k[1], "conflicts": v}
        for k, v in sorted(grouped.items(), key=lambda kv: kv[0][1] or "")
    ]
    return {"group_by": group_by, "groups": groups}


class ConflictPatch(BaseModel):
    status: str  # acknowledged | muted | open | resolved


@router.patch(
    "/resource-plans/{plan_id}/conflicts/{conflict_id}",
    response_model=ConflictOut,
)
def patch_conflict(
    plan_id: str,
    conflict_id: str,
    data: ConflictPatch,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    from app.models import PlanConflict, BacklogItem

    if conflict_id.startswith(LIVE_CONFLICT_PREFIX):
        raise HTTPException(
            409,
            "Пересечение с планом другой команды нельзя скрыть — "
            "оно пересчитывается само",
        )
    valid = {"open", "acknowledged", "muted", "resolved"}
    if data.status not in valid:
        raise HTTPException(422, f"status must be one of {sorted(valid)}")

    c = db.execute(
        select(PlanConflict).where(
            PlanConflict.id == conflict_id,
            PlanConflict.plan_id == plan_id,
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(404, "Conflict not found")

    c.status = data.status

    title = None
    if c.backlog_item_id:
        b = db.get(BacklogItem, c.backlog_item_id)
        title = b.title if b else None
    snap: dict = {
        "id": c.id,
        "type": c.type,
        "severity": c.severity,
        "status": c.status,
        "backlog_item_id": c.backlog_item_id,
        "backlog_item_title": title,
        "employee_id": c.employee_id,
        "assignment_id": c.assignment_id,
        "window_start": c.window_start,
        "window_end": c.window_end,
        "metric_value": c.metric_value,
        "message": c.message,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
    }

    db.commit()
    _announce(event_bus, bookings=False)
    return ConflictOut(**snap)


def _explain_live_conflict(db: Session, plan_id: str, conflict_id: str) -> dict:
    """Базовые поля «живого» пересечения — расшифровки часов у него нет."""
    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found")
    plan_rows = (
        db.execute(
            select(ResourcePlanAssignment)
            .options(joinedload(ResourcePlanAssignment.backlog_item))
            .where(ResourcePlanAssignment.plan_id == plan_id)
        )
        .scalars()
        .unique()
        .all()
    )
    c = next(
        (x for x in _live_conflicts(db, plan, list(plan_rows)) if x.id == conflict_id),
        None,
    )
    if c is None:
        raise HTTPException(404, "Conflict not found")
    return {
        "id": c.id,
        "type": c.type,
        "severity": c.severity,
        "message": c.message,
        "date": c.window_start.date().isoformat() if c.window_start else None,
        "employee_id": c.employee_id,
        "employee_name": c.employee_name,
        "available_hours": None,
        "demand_hours": None,
        "overload_pct": None,
        "contributors": [],
        "is_live": True,
    }


@router.get("/resource-plans/{plan_id}/conflicts/{conflict_id}/explain")
def explain_conflict(
    plan_id: str,
    conflict_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Расчёт конфликта в деталях: доступность сотрудника на проблемный день,
    список перекрывающих назначений с долей часов в день, итог demand vs available.

    Возвращает:
        type, severity, message, date (YYYY-MM-DD), employee_id, employee_name,
        available_hours, demand_hours, overload_pct, contributors[].

    Для не-OVERLOAD_* возвращает базовые поля без contributors, в том числе
    для «живых» пересечений с планами других команд (id `live:...`).
    """
    from datetime import timedelta as _td
    from app.models import Employee, PlanConflict

    if conflict_id.startswith(LIVE_CONFLICT_PREFIX):
        return _explain_live_conflict(db, plan_id, conflict_id)

    c = db.execute(
        select(PlanConflict).where(
            PlanConflict.id == conflict_id,
            PlanConflict.plan_id == plan_id,
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(404, "Conflict not found")

    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found")

    target_date = c.window_start.date() if c.window_start else None
    emp_name: Optional[str] = None
    if c.employee_id:
        e = db.get(Employee, c.employee_id)
        emp_name = e.display_name if e else None

    base = {
        "id": c.id,
        "type": c.type,
        "severity": c.severity,
        "message": c.message,
        "date": target_date.isoformat() if target_date else None,
        "employee_id": c.employee_id,
        "employee_name": emp_name,
        "available_hours": None,
        "demand_hours": None,
        "overload_pct": None,
        "contributors": [],
    }

    is_overload = c.type.startswith("OVERLOAD_")
    if not is_overload or not target_date or not c.employee_id:
        return base

    # Команда плана — нужна для build_availability (blocks/employees).
    team = plan.team
    employees = (
        db.execute(
            select(Employee).where(
                (Employee.team == team) if team else Employee.id == c.employee_id
            )
        )
        .scalars()
        .all()
    )
    # На всякий случай гарантируем, что виновник попал в выборку.
    if c.employee_id not in {e.id for e in employees}:
        owner = db.get(Employee, c.employee_id)
        if owner:
            employees.append(owner)

    svc = ResourcePlanningService(db)
    # Привлечённому дни вне команды плана — норма. Ёмкость остаётся «сырой»
    # (без броней других команд): перегрузку выравниватель меряет так же.
    try:
        cq_start, cq_end = svc._quarter_bounds(plan)
        borrowed_here = cto.borrowed_ids(db, team, cq_start, cq_end, [c.employee_id])
    except ValueError:
        borrowed_here = set()
    availability = svc.build_availability(
        employees, target_date, target_date,
        sb.resolve_blocked_days(db, employees, target_date, target_date, team),
        team=team, borrowed=borrowed_here,
    )
    avail_map = availability.get(c.employee_id, {})
    available_h = float(avail_map.get(target_date, 0.0))

    assignments = (
        db.execute(
            select(ResourcePlanAssignment)
            .options(joinedload(ResourcePlanAssignment.backlog_item).joinedload(BacklogItem.issue))
            .where(
                ResourcePlanAssignment.plan_id == plan_id,
                ResourcePlanAssignment.employee_id == c.employee_id,
            )
        )
        .scalars()
        .unique()
        .all()
    )

    phase_label = {"analyst": "Анализ", "dev": "Разработка", "qa": "Тестирование", "opo": "ОПЭ"}

    # Для распределения часов сегмента по рабочим дням нужна availability
    # сотрудника на весь его горизонт. Считаем по диапазону всех его назначений.
    emp_horizon_start = min(
        (a.start_date for a in assignments if a.start_date), default=target_date
    )
    emp_horizon_end = max(
        (a.end_date for a in assignments if a.end_date), default=target_date
    )
    owner_only = [e for e in employees if e.id == c.employee_id]
    full_avail = svc.build_availability(
        owner_only,
        emp_horizon_start,
        emp_horizon_end,
        sb.resolve_blocked_days(db, owner_only, emp_horizon_start, emp_horizon_end, team),
        team=team,
        borrowed=borrowed_here,
    ).get(c.employee_id, {})

    demand_total = 0.0
    contributors: List[dict] = []
    for a in assignments:
        if not a.start_date or not a.end_date or a.hours_allocated is None:
            continue
        if not (a.start_date <= target_date <= a.end_date):
            continue
        # Часы в этот день — как у выравнивателя (leveler._detect_overload):
        # из раскладки, у старых строк без неё — поровну по рабочим дням.
        per_day = _hours_on_day(a, target_date, full_avail)
        if per_day <= 0:
            continue
        working_days = 0
        d = a.start_date
        while d <= a.end_date:
            if full_avail.get(d, 0.0) > 0.0:
                working_days += 1
            d += _td(days=1)
        demand_total += per_day
        bi = a.backlog_item
        issue = bi.issue if bi else None
        contributors.append({
            "assignment_id": a.id,
            "backlog_item_id": a.backlog_item_id,
            "item_key": issue.key if issue else None,
            "item_title": bi.title if bi else "",
            "phase": a.phase,
            "phase_label": phase_label.get(a.phase, a.phase),
            "hours_per_day": round(per_day, 2),
            "hours_total": float(a.hours_allocated),
            "start_date": a.start_date.isoformat(),
            "end_date": a.end_date.isoformat(),
            "working_days": working_days,
        })

    contributors.sort(key=lambda x: -x["hours_per_day"])

    overload_pct = (demand_total / available_h * 100.0) if available_h > 0 else None

    base.update({
        "available_hours": round(available_h, 2),
        "demand_hours": round(demand_total, 2),
        "overload_pct": round(overload_pct, 0) if overload_pct is not None else None,
        "contributors": contributors,
    })
    return base


# ── /explain helpers (Task 9) ──────────────────────────────────────────────


PHASE_RU = {"analyst": "Анализ", "dev": "Разработка", "qa": "Тестирование", "opo": "ОПЭ"}
PREV_PHASE = {"dev": "analyst", "qa": "dev", "opo": "qa"}


def _ddmm(d: date) -> str:
    return f"{d.day:02d}.{d.month:02d}"


def _format_date_range(d_start: date, d_end: date) -> str:
    return _ddmm(d_start) if d_start == d_end else f"{_ddmm(d_start)}–{_ddmm(d_end)}"


def _plan_quarter_bounds(plan: "ResourcePlan") -> Optional[date]:
    """Начало квартала плана. None если квартал не парсится."""
    from app.services.capacity_service import QUARTER_MONTHS

    try:
        q_num = int(str(plan.quarter or "").strip().upper().replace("Q", ""))
    except (ValueError, AttributeError):
        return None
    months = QUARTER_MONTHS.get(q_num)
    if not months:
        return None
    year = plan.year or date.today().year
    return date(year, months[0], 1)


def _expected_start(
    a: "ResourcePlanAssignment",
    plan: "ResourcePlan",
    same_item_assignments: List["ResourcePlanAssignment"],
) -> Optional[date]:
    """Где фаза должна была стартовать по логике планировщика.

    analyst: q_start
    dev/qa/opo: max(end_date предыдущей фазы того же item) + 1 день
    """
    if a.phase == "analyst":
        return _plan_quarter_bounds(plan)
    prev_phase = PREV_PHASE.get(a.phase)
    if not prev_phase:
        return _plan_quarter_bounds(plan)
    prev_rows = [
        x for x in same_item_assignments
        if x.phase == prev_phase and x.end_date is not None
    ]
    if not prev_rows:
        return _plan_quarter_bounds(plan)
    return max(x.end_date for x in prev_rows) + _timedelta(days=1)


def _booking_label(b: cto.ExternalBooking) -> str:
    """«Разработка · план A» — фаза брони в плане другой команды."""
    return f"{PHASE_RU.get(b.phase, b.phase)} · план {b.team}"


def _bookings_on(
    d: date,
    employee_id: Optional[str],
    bookings: Optional[List[cto.ExternalBooking]],
) -> List[cto.ExternalBooking]:
    """Брони сотрудника в опорных планах других команд, где на день ``d`` есть часы."""
    return [
        b
        for b in bookings or ()
        if employee_id and b.employee_id == employee_id and b.daily_hours.get(d, 0.0) > 0.01
    ]


def _classify_day(
    d: date,
    employee_id: Optional[str],
    avail_map: Dict[date, float],
    other_assignments: List["ResourcePlanAssignment"],
    absences: list,
    calendar_map: dict,
    used_h: float,
    skip_assignment_id: Optional[str] = None,
    bookings: Optional[List[cto.ExternalBooking]] = None,
    blocked: Optional[Dict[date, sb.BlockHit]] = None,
) -> Dict[str, object]:
    """Классификация одного дня для daily_breakdown / algorithm_log.

    Возвращает dict {status, absence_reason, block_reason, blocker_*}.
    ``bookings`` — брони сотрудника в опорных планах других команд: день,
    который они съели целиком, — «занят» их задачей, а не блокировка.
    ``blocked`` — заблокированные периодами дни исполнителя в этом плане.
    """
    cal = calendar_map.get(d)
    if cal and not cal.is_workday:
        return {"status": "weekend" if d.weekday() >= 5 else "holiday"}
    if d.weekday() >= 5 and not cal:
        return {"status": "weekend"}
    absence = next(
        (
            ab for ab in absences
            if (employee_id is None or ab.employee_id == employee_id)
            and ab.start_date <= d <= ab.end_date
        ),
        None,
    )
    if absence is not None:
        return {
            "status": "absence",
            "absence_reason": absence.reason.label if absence.reason else "Отсутствие",
        }
    if used_h > 0:
        return {"status": "work"}
    hit = (blocked or {}).get(d)
    if hit is not None:
        return {"status": "blocked", "block_reason": hit.reason}
    avail_h = avail_map.get(d, 0.0)
    if avail_h <= 0.01:
        booking = max(
            _bookings_on(d, employee_id, bookings),
            key=lambda b: b.daily_hours[d],
            default=None,
        )
        if booking is not None:
            return {
                "status": "blocked_by_other",
                "blocker_item_key": booking.issue_key,
                "blocker_phase_label": _booking_label(booking),
            }
        # Доступность 0 без отпуска/праздника — блокировка (ScheduledBlock)
        return {"status": "absence", "absence_reason": "Блокировка"}
    blocker = next(
        (
            x for x in other_assignments
            if x.id != skip_assignment_id
            and x.employee_id == employee_id
            and x.start_date and x.end_date
            and x.start_date <= d <= x.end_date
        ),
        None,
    )
    if blocker:
        bi = blocker.backlog_item
        issue = bi.issue if bi else None
        return {
            "status": "blocked_by_other",
            "blocker_assignment_id": blocker.id,
            "blocker_item_key": issue.key if issue else None,
            "blocker_phase_label": PHASE_RU.get(blocker.phase, blocker.phase),
        }
    return {"status": "pre_start_idle"}


def _build_algorithm_log(
    a: "ResourcePlanAssignment",
    plan: "ResourcePlan",
    all_emp_assignments: List["ResourcePlanAssignment"],
    same_item_assignments: List["ResourcePlanAssignment"],
    avail_map: Dict[date, float],
    absences: list,
    calendar_map: dict,
    bookings: Optional[List[cto.ExternalBooking]] = None,
    blocked: Optional[Dict[date, sb.BlockHit]] = None,
) -> List[str]:
    """Текст «откуда дата старта» для боковой панели.

    Структура:
      1. Откуда плановый старт (квартал / предыдущая фаза).
      2. Если факт > план — группированный список причин сдвига по дням.
      3. Фактический старт.
      4. Доп. флаги (вне квартала, критический путь).
    """
    log: List[str] = []
    if a.phase == "analyst":
        log.append(f"Плановый старт = начало квартала ({plan.quarter} {plan.year}).")
    else:
        prev_phase = PREV_PHASE.get(a.phase)
        prev_rows = [
            x for x in same_item_assignments
            if x.phase == prev_phase and x.end_date is not None
        ] if prev_phase else []
        if prev_rows:
            p = max(prev_rows, key=lambda x: x.end_date or date.min)
            log.append(
                f"Плановый старт = следующий день после «{PHASE_RU[prev_phase]}» "
                f"({_ddmm(p.end_date)}) = {_ddmm(p.end_date + _timedelta(days=1))}."
            )
        else:
            log.append("Плановый старт = начало квартала (предыдущая фаза не найдена).")

    expected = _expected_start(a, plan, same_item_assignments)
    actual = a.start_date
    if expected and actual and expected < actual:
        # Группируем причины сдвига по подряд идущим дням с одинаковым статусом.
        groups: List[Dict[str, object]] = []
        d = expected
        while d < actual:
            info = _classify_day(
                d,
                a.employee_id,
                avail_map,
                all_emp_assignments,
                absences,
                calendar_map,
                used_h=0.0,
                skip_assignment_id=a.id,
                bookings=bookings,
                blocked=blocked,
            )
            key = (
                info["status"],
                info.get("absence_reason"),
                info.get("block_reason"),
                info.get("blocker_item_key"),
                info.get("blocker_phase_label"),
            )
            if groups and groups[-1]["key"] == key:
                groups[-1]["end"] = d
            else:
                groups.append({"key": key, "start": d, "end": d, "info": info})
            d += _timedelta(days=1)

        if groups:
            shift_days = (actual - expected).days
            log.append(f"Сдвиг на {shift_days} д. из-за:")
            for g in groups:
                rng = _format_date_range(g["start"], g["end"])
                info = g["info"]
                status = info["status"]
                if status == "absence":
                    log.append(f"  · {rng} — отсутствие ({info.get('absence_reason')}).")
                elif status == "blocked":
                    log.append(f"  · {rng} — заблокировано ({info.get('block_reason')}).")
                elif status == "holiday":
                    log.append(f"  · {rng} — праздник.")
                elif status == "weekend":
                    log.append(f"  · {rng} — выходной.")
                elif status == "blocked_by_other":
                    blocker_key = info.get("blocker_item_key") or "—"
                    blocker_phase = info.get("blocker_phase_label") or ""
                    log.append(
                        f"  · {rng} — занят: {blocker_key} «{blocker_phase}»."
                    )
                else:
                    log.append(
                        f"  · {rng} — день свободен, но фаза сюда не встала "
                        f"(выравнивание перегрузки или зависимость)."
                    )

    if actual:
        log.append(f"Фактический старт: {_ddmm(actual)}.")
    if a.out_of_quarter:
        log.append("Фаза выходит за пределы квартала — часов не хватает в окне.")
    if a.is_on_critical_path:
        log.append(f"На критическом пути. Резерв: {a.slack_days or 0:.0f} д.")
    return log


def _parse_daily_map(raw_json: Optional[str]) -> Dict[date, float]:
    """daily_hours_json → {date: hours}; пустой/битый → {}."""
    if not raw_json:
        return {}
    try:
        raw = _json.loads(raw_json)
        return {date.fromisoformat(k): float(v) for k, v in raw.items()}
    except (_json.JSONDecodeError, ValueError):
        return {}


def _day_co_occupants(
    d: date,
    employee_id: Optional[str],
    others_parsed: List,
    skip_assignment_id: Optional[str],
) -> List[DayCoOccupant]:
    """Другие фазы того же сотрудника, занявшие часы в день ``d``.

    ``others_parsed`` — список ``(assignment, {date: hours})`` (часы уже
    распарсены из daily_hours_json, чтобы не парсить json на каждый день).
    """
    out: List[DayCoOccupant] = []
    for x, daily in others_parsed:
        if x.id == skip_assignment_id:
            continue
        if employee_id is None or x.employee_id != employee_id:
            continue
        h = daily.get(d, 0.0)
        if h > 0.01:
            issue = x.backlog_item.issue if x.backlog_item else None
            out.append(DayCoOccupant(
                item_key=issue.key if issue else None,
                phase_label=PHASE_RU.get(x.phase, x.phase),
                hours=round(h, 2),
            ))
    return out


def _build_daily_breakdown(
    a: "ResourcePlanAssignment",
    avail_map: Dict[date, float],
    other_assignments: List["ResourcePlanAssignment"],
    absences: list,
    calendar_map: dict,
    expected_start: Optional[date] = None,
    bookings: Optional[List[cto.ExternalBooking]] = None,
    blocked: Optional[Dict[date, sb.BlockHit]] = None,
) -> List[DailyBreakdownItem]:
    """Посуточная разбивка фазы.

    Если ``expected_start`` < ``a.start_date`` — таблица расширяется влево,
    pre-start строки получают ``is_pre_start=True`` и причину сдвига
    (отпуск/выходной/праздник/занят/свободен-но-сдвинут). ``bookings`` —
    брони исполнителя в планах других команд: занятый ими день — «занят»,
    их часы в рабочий день — среди «куда ушёл остаток дня».
    """
    if not a.start_date or not a.end_date:
        return []
    daily_used = _parse_daily_map(a.daily_hours_json)
    # Пред-парсим часы остальных назначений один раз — для co-occupant'ов.
    others_parsed = [
        (x, _parse_daily_map(x.daily_hours_json)) for x in other_assignments
    ]
    items: List[DailyBreakdownItem] = []
    range_start = (
        expected_start
        if expected_start is not None and expected_start < a.start_date
        else a.start_date
    )
    d = range_start
    while d <= a.end_date:
        used_h = daily_used.get(d, 0.0)
        avail_h = avail_map.get(d, 0.0)
        is_pre = d < a.start_date
        info = _classify_day(
            d,
            a.employee_id,
            avail_map,
            other_assignments,
            absences,
            calendar_map,
            used_h=used_h,
            skip_assignment_id=a.id,
            bookings=bookings,
            blocked=blocked,
        )
        status = info["status"]
        # На рабочем дне фаза могла взять лишь часть часов — остаток ушёл
        # другим фазам этого сотрудника, в том числе в планах других команд.
        # Показываем их, чтобы было видно куда делось «Доступно − Потрачено».
        co_occupants = (
            _day_co_occupants(d, a.employee_id, others_parsed, a.id)
            + [
                DayCoOccupant(
                    item_key=b.issue_key,
                    phase_label=_booking_label(b),
                    hours=round(b.daily_hours[d], 2),
                )
                for b in _bookings_on(d, a.employee_id, bookings)
            ]
            if status == "work"
            else []
        )
        items.append(DailyBreakdownItem(
            date=d,
            available_hours=avail_h,
            used_hours=used_h,
            status=status,
            blocker_assignment_id=info.get("blocker_assignment_id"),
            blocker_item_key=info.get("blocker_item_key"),
            blocker_phase_label=info.get("blocker_phase_label"),
            absence_reason=info.get("absence_reason"),
            block_reason=info.get("block_reason"),
            is_pre_start=is_pre,
            co_occupants=co_occupants,
        ))
        d += _timedelta(days=1)
    return items


def _build_absences_in_window(
    a: "ResourcePlanAssignment",
    absences: list,
    calendar_map: dict,
) -> List[AbsenceWindowItem]:
    if not a.start_date or not a.end_date:
        return []
    items: List[AbsenceWindowItem] = [
        AbsenceWindowItem(
            date_start=max(ab.start_date, a.start_date),
            date_end=min(ab.end_date, a.end_date),
            reason_label=ab.reason.label if ab.reason else "Отсутствие",
            is_holiday=False,
        )
        for ab in absences
    ]
    # Праздники в окне из карты календаря
    for cal_date, cal_row in calendar_map.items():
        if not cal_row.is_workday and cal_row.kind in ("holiday", "preholiday"):
            items.append(AbsenceWindowItem(
                date_start=cal_date,
                date_end=cal_date,
                reason_label="Праздник РФ",
                is_holiday=True,
            ))
    return items


def _plan_involvement_defaults(db: Session, plan_id: Optional[str]) -> Dict[str, float]:
    """Справочник вовлечённости команды на квартал плана: роль → значение."""
    plan = db.get(ResourcePlan, plan_id) if plan_id else None
    if plan is None:
        return {}
    try:
        quarter = int(str(plan.quarter or "").upper().lstrip("Q"))
    except ValueError:
        return {}
    return team_defaults(db, plan.team, plan.year, quarter or None)


def _personal_involvement(
    db: Session, plan_id: Optional[str], employee_id: Optional[str],
) -> Optional[float]:
    """Личная вовлечённость исполнителя на квартал плана; None — не задана."""
    if not plan_id or not employee_id:
        return None
    plan = db.get(ResourcePlan, plan_id)
    quarter = cto.quarter_num(plan.quarter) if plan is not None else None
    if plan is None or not plan.year or not quarter:
        return None
    s = personal_for(db, [employee_id], plan.year, quarter).get(employee_id)
    return s.involvement if s is not None else None


def _effective_involvement(
    db: Session, a: "ResourcePlanAssignment", bi: "BacklogItem",
) -> tuple[Optional[float], Optional[InvolvementSource]]:
    """Вовлечённость фазы так же, как её считает планировщик, и её источник:
    "task" — зафиксирована в фазе, "employee" — личная исполнителя, "team" —
    справочник команды; (None, None) — не задана нигде."""
    personal = _personal_involvement(db, a.plan_id, a.employee_id)
    inv = effective_for_phase(
        bi, a.phase, _plan_involvement_defaults(db, a.plan_id), personal
    )
    if inv is None:
        return None, None
    if getattr(bi, PHASE_FIELD[a.phase]) is not None:
        return inv, "task"
    return inv, "employee" if personal is not None else "team"


def _build_phase_calc(
    a: "ResourcePlanAssignment",
    bi: Optional["BacklogItem"],
    inv: Optional[float],
    inv_source: Optional[InvolvementSource],
) -> Optional[PhaseCalcDetails]:
    """Расчёт фазы; ``inv``/``inv_source`` — из `_effective_involvement`."""
    if not bi:
        return None
    phase = a.phase
    dur_field = {
        "analyst": "duration_analyst_days",
        "dev": "duration_dev_days",
        "qa": "duration_qa_days",
        "opo": "duration_launch_days",
    }.get(phase)
    inv_field = {
        "analyst": "involvement_analyst",
        "dev": "involvement_dev",
        "qa": "involvement_qa",
        "opo": "involvement_launch",
    }.get(phase)
    par_field = {
        "analyst": "parallel_count_analyst",
        "dev": "parallel_count_dev",
        "qa": "parallel_count_qa",
        "opo": None,
    }.get(phase)
    if dur_field is None or inv_field is None:
        return None
    duration = getattr(bi, dur_field, None)
    parallel = getattr(bi, par_field, None) if par_field else None
    # 0% — это 0%, а не «не задана»: планировщик даёт такой фазе 0 ч в день.
    inv_pct = int(inv * 100) if inv is not None else None
    daily_cap = 8.0 * (1.0 if inv is None else inv) * (parallel or 1)
    return PhaseCalcDetails(
        duration_days_jira=int(duration) if duration else None,
        involvement_pct=inv_pct,
        involvement_source=inv_source,
        parallel_count=int(parallel or 1),
        role_pct=None,
        daily_capacity_hours=round(daily_cap, 2),
    )


def _build_hours_summary(
    a: "ResourcePlanAssignment",
    avail_map: Dict[date, float],
) -> Optional[HoursSummary]:
    if not a.start_date or not a.end_date or a.hours_allocated is None:
        return None
    # Без раскладки (старая строка) считаем все часы потраченными; пустая
    # раскладка — фаза не размещена, не потрачено ничего.
    layout = _parse_daily_hours(a.daily_hours_json)
    daily_used: Dict[date, float] = {}
    if layout is not None:
        try:
            daily_used = {date.fromisoformat(k): float(v) for k, v in layout.items()}
        except (ValueError, TypeError):
            layout = None
    used = sum(daily_used.values()) if layout is not None else float(a.hours_allocated)
    total = float(a.hours_allocated)
    workdays = 0
    blocked = 0
    d = a.start_date
    while d <= a.end_date:
        if d in daily_used:
            workdays += 1
        elif avail_map.get(d, 0.0) > 0.0:
            blocked += 1
        d += _timedelta(days=1)
    return HoursSummary(
        total=round(total, 2),
        used=round(used, 2),
        remaining=round(max(0.0, total - used), 2),
        workdays=workdays,
        blocked_days=blocked,
    )


@router.get("/resource-plans/{plan_id}/assignments/{assignment_id}/explain")
def explain_assignment(
    plan_id: str,
    assignment_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Расчёт всех конфликтов, связанных с конкретным назначением.

    Используется боковой панелью при клике на фазе: показать почему бар «красный».
    Для каждого PlanConflict, у которого `assignment_id == aid` или
    `employee_id == assignment.employee_id` и окно пересекает [start, end],
    возвращается breakdown (как в /conflicts/{cid}/explain).

    Также возвращает расширенные поля (Task 9):
    - algorithm_log: текстовое объяснение откуда взялась дата старта
    - daily_breakdown: посуточная разбивка usage/availability/статус
    - absences_in_window: отсутствия и праздники в окне фазы
    - phase_calc: параметры расчёта фазы из бэклога
    - hours_summary: сводка часов фазы
    """
    from app.models import Absence, Employee, PlanConflict, ProductionCalendarDay

    a = db.execute(
        select(ResourcePlanAssignment)
        .options(
            joinedload(ResourcePlanAssignment.backlog_item).joinedload(BacklogItem.issue),
            joinedload(ResourcePlanAssignment.backlog_item),
            joinedload(ResourcePlanAssignment.employee),
        )
        .where(
            ResourcePlanAssignment.id == assignment_id,
            ResourcePlanAssignment.plan_id == plan_id,
        )
    ).scalar_one_or_none()
    if not a:
        raise HTTPException(404, "Assignment not found")
    plan = db.get(ResourcePlan, plan_id)
    if not plan:
        raise HTTPException(404, "Plan not found")

    emp_name: Optional[str] = a.employee.display_name if a.employee else None

    # Сохранить legacy summary для обратной совместимости (frontend Task 14 переключится на новый shape)
    summary = {
        "assignment_id": a.id,
        "phase": a.phase,
        "employee_id": a.employee_id,
        "employee_name": emp_name,
        "start_date": a.start_date.isoformat() if a.start_date else None,
        "end_date": a.end_date.isoformat() if a.end_date else None,
        "hours_allocated": float(a.hours_allocated) if a.hours_allocated is not None else None,
        "is_on_critical_path": bool(a.is_on_critical_path),
        "slack_days": float(a.slack_days) if a.slack_days is not None else None,
    }

    # Конфликты, привязанные к этому назначению.
    rows = (
        db.execute(
            select(PlanConflict).where(
                PlanConflict.plan_id == plan_id,
                PlanConflict.assignment_id == assignment_id,
                PlanConflict.status.in_(["open", "acknowledged"]),
            )
        )
        .scalars()
        .all()
    )

    team = plan.team
    employees = (
        db.execute(
            select(Employee).where(Employee.team == team)
            if team
            else select(Employee)
        )
        .scalars()
        .all()
    )
    if a.employee_id and a.employee_id not in {e.id for e in employees}:
        owner = db.get(Employee, a.employee_id)
        if owner:
            employees.append(owner)

    svc = ResourcePlanningService(db)
    phase_label = {"analyst": "Анализ", "dev": "Разработка", "qa": "Тестирование", "opo": "ОПЭ"}

    # Кэш availability сотрудника на горизонте плана.
    all_emp_assignments = (
        db.execute(
            select(ResourcePlanAssignment)
            .options(joinedload(ResourcePlanAssignment.backlog_item).joinedload(BacklogItem.issue))
            .where(
                ResourcePlanAssignment.plan_id == plan_id,
                ResourcePlanAssignment.employee_id == a.employee_id,
            )
        )
        .scalars()
        .unique()
        .all()
        if a.employee_id
        else []
    )
    # Все фазы той же инициативы (на любого сотрудника) — нужны для
    # вычисления планового старта (конец предыдущей фазы) и трассы сдвига.
    same_item_assignments = (
        db.execute(
            select(ResourcePlanAssignment)
            .where(
                ResourcePlanAssignment.plan_id == plan_id,
                ResourcePlanAssignment.backlog_item_id == a.backlog_item_id,
            )
        )
        .scalars()
        .unique()
        .all()
    )
    expected_start_date = _expected_start(a, plan, same_item_assignments)
    # Левая граница окна для horizon/calendar/absences — берём минимум из
    # фактического старта и планового, чтобы pre-start строки получили
    # корректную классификацию (отпуск/выходной/занят).
    window_start_left = a.start_date
    if expected_start_date and a.start_date and expected_start_date < a.start_date:
        window_start_left = expected_start_date
    horizon_start = min(
        (x.start_date for x in all_emp_assignments if x.start_date),
        default=window_start_left,
    )
    if window_start_left and (horizon_start is None or window_start_left < horizon_start):
        horizon_start = window_start_left
    horizon_end = max((x.end_date for x in all_emp_assignments if x.end_date), default=a.end_date)
    full_avail: Dict[date, float] = {}
    # Ёмкость без броней других команд — по ней выравниватель и расшифровка
    # конфликта меряют перегрузку.
    raw_full_avail: Dict[date, float] = {}
    other_bookings: List[cto.ExternalBooking] = []
    owner_blocked: Dict[date, sb.BlockHit] = {}
    if a.employee_id and horizon_start and horizon_end:
        # Привлечённому дни вне команды плана — норма, а не «вне команды».
        try:
            eq_start, eq_end = svc._quarter_bounds(plan)
            borrowed_here = cto.borrowed_ids(
                db, plan.team, eq_start, eq_end, [a.employee_id]
            )
            yields_here = borrowed_here | cto.guest_ids(
                db, plan.team, eq_start, eq_end, [a.employee_id]
            )
        except ValueError:
            borrowed_here = set()
            yields_here = set()
        owner_only = [e for e in employees if e.id == a.employee_id]
        owner_hits = sb.resolve_blocked_days(db, owner_only, horizon_start, horizon_end, plan.team)
        owner_blocked = owner_hits.get(a.employee_id, {})
        raw_avail = svc.build_availability(
            owner_only,
            horizon_start,
            horizon_end,
            owner_hits,
            team=plan.team,
            borrowed=borrowed_here,
        )
        raw_full_avail = raw_avail.get(a.employee_id, {})
        # «Доступно» — за вычетом броней других команд по правилу «сначала
        # домашняя команда»: ровно то, что видел планировщик при раскладке.
        other_bookings = cto.subtractable(
            cto.external_bookings(
                db,
                team=plan.team,
                year=plan.year,
                quarter=cto.quarter_num(plan.quarter),
                employee_ids=[a.employee_id],
                start=horizon_start,
                end=horizon_end,
            ),
            borrowed_here,
        )
        # Прочие работы каждый день — как у планировщика: доля человека
        # вычитается, если план его уступает.
        base_here = cto.base_other_share(
            db,
            [e for e in employees if e.id in yields_here],
            plan.year,
            cto.quarter_num(plan.quarter),
        )
        full_avail = cto.subtract_occupancy(
            raw_avail, cto.busy_hours(other_bookings, raw_avail, base_here)
        ).get(a.employee_id, {})

    # Calendar map для окна фазы (расширено влево до expected_start для трассы).
    calendar_map: Dict[date, "ProductionCalendarDay"] = {}
    if a.start_date and a.end_date:
        cal_left = window_start_left or a.start_date
        cal_rows = (
            db.execute(
                select(ProductionCalendarDay).where(
                    ProductionCalendarDay.date >= cal_left,
                    ProductionCalendarDay.date <= a.end_date,
                )
            )
            .scalars()
            .all()
        )
        calendar_map = {row.date: row for row in cal_rows}

    # Коэффициент вовлечённости для текущей фазы (из BacklogItem).
    # «Доступно» в детализации = календарь × involvement, чтобы единообразно
    # для всех фаз (Анализ/Разработка/Тестирование/ОПЭ) показывать сколько
    # часов реально может уйти на этот проект, а не голый календарь.
    # Считается один раз: та же вовлечённость — в блоке расчёта фазы ниже.
    _bi_for_inv = db.get(BacklogItem, a.backlog_item_id) if a.backlog_item_id else None
    _inv_raw, _inv_source = (
        _effective_involvement(db, a, _bi_for_inv) if _bi_for_inv else (None, None)
    )
    _inv_value = float(_inv_raw) if _inv_raw is not None else 1.0

    # QA — внешний ресурс без сотрудника. Доступность по дням = 8ч × involvement_qa
    # на рабочих днях, 0 на выходных/праздниках.
    if a.phase == "qa" and not full_avail and a.start_date and a.end_date:
        qa_daily = 8.0 * _inv_value
        d_iter = a.start_date
        while d_iter <= a.end_date:
            cal = calendar_map.get(d_iter)
            if cal is not None:
                is_workday = cal.is_workday
            else:
                is_workday = d_iter.weekday() < 5
            full_avail[d_iter] = qa_daily if is_workday else 0.0
            d_iter += _timedelta(days=1)
    elif a.phase != "qa" and full_avail:
        # Для не-QA фаз full_avail — свободное по календарю (минус отсутствия
        # и брони других команд). Потолок дня — как у планировщика
        # (_daily_role_capacity внутри compute_schedule): не больше 8 ч ×
        # вовлечённость × параллельность и не больше свободного.
        _day_cap = ResourcePlanningService._daily_role_capacity(
            avail_hours=8.0,
            involvement=_inv_raw,
            parallel_count=(
                _resolve_parallel_count_legacy(_bi_for_inv, a.phase)
                if _bi_for_inv else 1
            ),
        )
        full_avail = {d: min(h, _day_cap) for d, h in full_avail.items()}

    # Отсутствия сотрудника в окне фазы (расширено влево до expected_start
    # для трассы сдвига).
    absences_in_window_raw: List["Absence"] = []
    if a.employee_id and a.start_date and a.end_date:
        absence_left = window_start_left or a.start_date
        absences_in_window_raw = (
            db.execute(
                select(Absence)
                .options(joinedload(Absence.reason))
                .where(
                    Absence.employee_id == a.employee_id,
                    Absence.start_date <= a.end_date,
                    Absence.end_date >= absence_left,
                )
            )
            .scalars()
            .all()
        )

    conflicts_out: List[dict] = []
    for c in rows:
        target_date = c.window_start.date() if c.window_start else None
        item: dict = {
            "id": c.id,
            "type": c.type,
            "severity": c.severity,
            "message": c.message,
            "date": target_date.isoformat() if target_date else None,
            "available_hours": None,
            "demand_hours": None,
            "overload_pct": None,
            "contributors": [],
            "is_live": False,
        }
        is_overload = c.type.startswith("OVERLOAD_")
        if is_overload and target_date and c.employee_id:
            # Ёмкость — «сырая», как у выравнивателя и расшифровки конфликта:
            # иначе одна и та же перегрузка показывала бы разные числа.
            avail = float(raw_full_avail.get(target_date, 0.0))
            demand_total = 0.0
            contribs: List[dict] = []
            for x in all_emp_assignments:
                if not x.start_date or not x.end_date or x.hours_allocated is None:
                    continue
                if not (x.start_date <= target_date <= x.end_date):
                    continue
                per_day_actual = _hours_on_day(x, target_date, raw_full_avail)
                if per_day_actual <= 0:
                    continue
                demand_total += per_day_actual
                bi = x.backlog_item
                issue = bi.issue if bi else None
                # working_days для отображения (легаси fallback)
                wd_display = 0
                d2 = x.start_date
                while d2 <= x.end_date:
                    if raw_full_avail.get(d2, 0.0) > 0.0:
                        wd_display += 1
                    d2 += _timedelta(days=1)
                contribs.append({
                    "assignment_id": x.id,
                    "backlog_item_id": x.backlog_item_id,
                    "item_key": issue.key if issue else None,
                    "item_title": bi.title if bi else "",
                    "phase": x.phase,
                    "phase_label": phase_label.get(x.phase, x.phase),
                    "hours_per_day": round(per_day_actual, 2),
                    "hours_total": float(x.hours_allocated),
                    "start_date": x.start_date.isoformat(),
                    "end_date": x.end_date.isoformat(),
                    "working_days": wd_display,
                })
            contribs.sort(key=lambda r: -r["hours_per_day"])
            pct = (demand_total / avail * 100.0) if avail > 0 else None
            item.update({
                "available_hours": round(avail, 2),
                "demand_hours": round(demand_total, 2),
                "overload_pct": round(pct, 0) if pct is not None else None,
                "contributors": contribs,
            })
        conflicts_out.append(item)

    # «Живые» пересечения этой фазы с планами других команд: считаются по
    # всем фазам её исполнителя в плане — так же, как на диаграмме.
    for live_c in _live_conflicts(db, plan, list(all_emp_assignments)):
        if live_c.assignment_id != a.id:
            continue
        conflicts_out.append({
            "id": live_c.id,
            "type": live_c.type,
            "severity": live_c.severity,
            "message": live_c.message,
            "date": live_c.window_start.date().isoformat() if live_c.window_start else None,
            "available_hours": None,
            "demand_hours": None,
            "overload_pct": None,
            "contributors": [],
            "is_live": True,
        })

    _phase_calc = _build_phase_calc(a, _bi_for_inv, _inv_raw, _inv_source)
    _hours_summary = _build_hours_summary(a, full_avail)

    return {
        # Новый shape (Task 9)
        "assignment": _assignment_to_out(
            a, context=resource_items(db, plan, [a.backlog_item])[a.backlog_item_id],
            worklog_hours_actual=_assignment_actual(db, a, plan.team),
        ).model_dump(mode="json"),
        "conflicts": conflicts_out,
        "algorithm_log": _build_algorithm_log(
            a, plan, all_emp_assignments, same_item_assignments,
            full_avail, absences_in_window_raw, calendar_map,
            bookings=other_bookings, blocked=owner_blocked,
        ),
        "daily_breakdown": [
            item.model_dump(mode="json")
            for item in _build_daily_breakdown(
                a, full_avail, all_emp_assignments, absences_in_window_raw,
                calendar_map, expected_start=expected_start_date,
                bookings=other_bookings, blocked=owner_blocked,
            )
        ],
        "absences_in_window": [
            item.model_dump(mode="json")
            for item in _build_absences_in_window(a, absences_in_window_raw, calendar_map)
        ],
        "phase_calc": _phase_calc.model_dump(mode="json") if _phase_calc is not None else None,
        "hours_summary": _hours_summary.model_dump(mode="json") if _hours_summary is not None else None,
        # Legacy back-compat (будет удалён в Task 14)
        "summary": summary,
    }


# ── Diff ───────────────────────────────────────────────────────────────────


class PlanDiffOut(BaseModel):
    baseline_id: str
    scenario_id: str
    assignment_shifts: List[dict]
    baseline_metrics: dict
    scenario_metrics: dict


@router.get(
    "/resource-plans/{scenario_id}/diff/{baseline_id}",
    response_model=PlanDiffOut,
)
def get_plan_diff(
    scenario_id: str,
    baseline_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    from app.services.plan_diff import diff_plans

    try:
        return diff_plans(db, baseline_id, scenario_id)
    except ValueError as e:
        raise HTTPException(404, str(e))


# ── Fork ───────────────────────────────────────────────────────────────────


class ForkRequest(BaseModel):
    label: Optional[str] = None


@router.post(
    "/resource-plans/{plan_id}/fork",
    response_model=ResourcePlanOut,
    status_code=201,
)
def fork_plan(
    plan_id: str,
    data: ForkRequest,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    from app.models import PlanItemDependency

    def work() -> ResourcePlanOut:
        src = db.get(ResourcePlan, plan_id)
        if not src:
            raise HTTPException(404, "ResourcePlan not found")

        new_plan = ResourcePlan(
            scenario_id=src.scenario_id,
            team=src.team,
            quarter=src.quarter,
            year=src.year,
            status=src.status,
            parent_plan_id=src.id,
            is_baseline=False,
            label=data.label,
        )
        db.add(new_plan)
        db.flush()

        src_assignments = (
            db.execute(
                select(ResourcePlanAssignment).where(
                    ResourcePlanAssignment.plan_id == src.id
                )
            )
            .scalars()
            .all()
        )
        for a in src_assignments:
            db.add(
                ResourcePlanAssignment(
                    plan_id=new_plan.id,
                    backlog_item_id=a.backlog_item_id,
                    phase=a.phase,
                    employee_id=a.employee_id,
                    part_number=a.part_number,
                    opo_part=a.opo_part,
                    hours_allocated=a.hours_allocated,
                    start_date=a.start_date,
                    end_date=a.end_date,
                    is_on_critical_path=a.is_on_critical_path,
                    slack_days=a.slack_days,
                    # Manual-edit state — без этих полей форк терял пины и
                    # редактировал бы расписание с нуля при первом compute.
                    pinned_employee=a.pinned_employee,
                    pinned_start=a.pinned_start,
                    pinned_split=a.pinned_split,
                    predecessors_user_set=a.predecessors_user_set,
                    manual_edit_at=a.manual_edit_at,
                    daily_hours_json=a.daily_hours_json,
                    out_of_quarter=a.out_of_quarter,
                )
            )

        src_deps = (
            db.execute(
                select(PlanItemDependency).where(PlanItemDependency.plan_id == src.id)
            )
            .scalars()
            .all()
        )
        for d in src_deps:
            db.add(
                PlanItemDependency(
                    plan_id=new_plan.id,
                    from_item_id=d.from_item_id,
                    to_item_id=d.to_item_id,
                    dep_type=d.dep_type,
                    lag_days=d.lag_days,
                    source=d.source,
                )
            )

        # Conflicts intentionally NOT cloned (forks start clean)

        snap = {
            "id": new_plan.id,
            "scenario_id": new_plan.scenario_id,
            "team": new_plan.team,
            "quarter": new_plan.quarter,
            "year": new_plan.year,
            "status": new_plan.status,
            "computed_at": new_plan.computed_at,
            "created_at": new_plan.created_at,
            "parent_plan_id": new_plan.parent_plan_id,
            "is_baseline": new_plan.is_baseline,
            "label": new_plan.label,
        }
        db.commit()
        return ResourcePlanOut(**snap)

    out = work()
    # Копия не бывает опорным планом — брони других команд прежние.
    _announce(event_bus, bookings=False)
    return out


@router.get(
    "/resource-plans/{plan_id}/dependencies",
    response_model=List[DependencyOut],
)
def list_dependencies(
    plan_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    from app.models import PlanItemDependency

    if not db.get(ResourcePlan, plan_id):
        raise HTTPException(404, "ResourcePlan not found")
    rows = db.execute(
        select(PlanItemDependency).where(PlanItemDependency.plan_id == plan_id)
    ).scalars().all()
    return [
        DependencyOut(
            id=d.id,
            plan_id=d.plan_id,
            from_item_id=d.from_item_id,
            to_item_id=d.to_item_id,
            dep_type=d.dep_type,
            lag_days=d.lag_days,
            source=d.source,
        )
        for d in rows
    ]


@router.post(
    "/resource-plans/{plan_id}/dependencies",
    response_model=DependencyOut,
    status_code=201,
)
def create_dependency(
    plan_id: str,
    data: DependencyCreate,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    from app.models import PlanItemDependency

    if not db.get(ResourcePlan, plan_id):
        raise HTTPException(404, "ResourcePlan not found")
    if data.from_item_id == data.to_item_id:
        raise HTTPException(422, "Cannot create self-dependency")
    if data.dep_type not in ("FS", "SS", "FF", "SF"):
        raise HTTPException(422, "dep_type must be one of FS|SS|FF|SF")
    dep = PlanItemDependency(
        plan_id=plan_id,
        from_item_id=data.from_item_id,
        to_item_id=data.to_item_id,
        dep_type=data.dep_type,
        lag_days=data.lag_days,
        source="manual",
    )
    db.add(dep)
    db.flush()  # id связи выдаётся при записи в базу — он нужен ответу
    plan = db.get(ResourcePlan, plan_id)
    if plan:
        plan.status = "stale"
    snap = DependencyOut(
        id=dep.id,
        plan_id=plan_id,
        from_item_id=dep.from_item_id,
        to_item_id=dep.to_item_id,
        dep_type=dep.dep_type,
        lag_days=dep.lag_days,
        source=dep.source,
    )
    db.commit()
    _announce(event_bus, bookings=False)
    return snap


@router.patch(
    "/resource-plans/{plan_id}/dependencies/{dep_id}",
    response_model=DependencyOut,
)
def patch_dependency(
    plan_id: str,
    dep_id: str,
    data: DependencyPatch,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    from app.models import PlanItemDependency

    dep = db.execute(
        select(PlanItemDependency).where(
            PlanItemDependency.id == dep_id,
            PlanItemDependency.plan_id == plan_id,
        )
    ).scalar_one_or_none()
    if not dep:
        raise HTTPException(404, "Dependency not found")
    patch = data.model_dump(exclude_unset=True)
    if "dep_type" in patch and patch["dep_type"] not in ("FS", "SS", "FF", "SF"):
        raise HTTPException(422, "dep_type must be one of FS|SS|FF|SF")
    for k, v in patch.items():
        setattr(dep, k, v)
    plan = db.get(ResourcePlan, plan_id)
    if plan:
        plan.status = "stale"
    snap = DependencyOut(
        id=dep.id,
        plan_id=plan_id,
        from_item_id=dep.from_item_id,
        to_item_id=dep.to_item_id,
        dep_type=dep.dep_type,
        lag_days=dep.lag_days,
        source=dep.source,
    )
    db.commit()
    _announce(event_bus, bookings=False)
    return snap


@router.delete(
    "/resource-plans/{plan_id}/dependencies/{dep_id}",
    status_code=204,
)
def delete_dependency(
    plan_id: str,
    dep_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    from app.models import PlanItemDependency

    dep = db.execute(
        select(PlanItemDependency).where(
            PlanItemDependency.id == dep_id,
            PlanItemDependency.plan_id == plan_id,
        )
    ).scalar_one_or_none()
    if not dep:
        raise HTTPException(404, "Dependency not found")
    db.delete(dep)
    plan = db.get(ResourcePlan, plan_id)
    if plan:
        plan.status = "stale"
    db.commit()
    _announce(event_bus, bookings=False)
    return None


class QualityMetricSchema(BaseModel):
    plan_id: str
    overload_days_pct: float
    late_count: int
    mean_utilization_pct: float
    computed_at: datetime


@router.get(
    "/resource-plans/{plan_id}/quality",
    response_model=QualityMetricSchema,
)
def get_plan_quality(
    plan_id: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
) -> QualityMetricSchema:
    """Метрика качества плана: % перегрузок, просрочки, использование ёмкости."""
    try:
        metric = PlanQualityService(db).compute(plan_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return QualityMetricSchema(
        plan_id=metric["plan_id"],
        overload_days_pct=metric["overload_days_pct"],
        late_count=metric["late_count"],
        mean_utilization_pct=metric["mean_utilization_pct"],
        computed_at=datetime.now(timezone.utc),
    )
