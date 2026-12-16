"""Сервис ресурсного планирования — расписание фаз инициатив на квартал."""

from __future__ import annotations

import calendar as cal_module
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Dict, List, Optional, Set, Tuple

from dateutil.relativedelta import relativedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.models import (
    Absence,
    BacklogItem,
    Employee,
    PlanningScenario,
    ProductionCalendarDay,
    ResourcePlan,
    ResourcePlanAssignment,
    ScenarioAllocation,
)
from app.services import opo_policy, team_membership as tm
from app.services import cross_team_occupancy as cto
from app.services import scheduled_blocks as sb
from app.services import subgroup_shares as ss
from app.services.allocation_estimates import effective_estimate_hours
from app.services.jira_developer import jira_developers_for_items
from app.services.involvement_default_service import effective_for_phase, team_defaults
from app.services.personal_settings import personal_for
from app.services.plan_common import PHASE_LABEL
from app.services.project_people import People, approved_projects, jira_source, people_for, team_sources
from app.services.project_stages import EPICS, _initiative, project_period, team_priorities
from app.services.rcpsp_leveler import RcpspLeveler

PHASE_ORDER = ["analyst", "dev", "qa", "opo"]
PHASE_HOURS_FIELD = {
    "analyst": "estimate_analyst_hours",
    "dev": "estimate_dev_hours",
    "qa": "estimate_qa_hours",
    "opo": "estimate_opo_hours",
}
DEFAULT_HOURS_PER_DAY = 6.0

# Preempting phases: разрывают чужие фазы того же сотрудника. На фронте/UX это
# означает, что Анализ/Разработка младших по приоритету задач показывают зазор
# = окно preempting-фазы старшей задачи. Конфиг-флаг — расширяется в будущем
# (например, "Приоритет"/"Важный" на любой фазе).
# ОПЭ намеренно НЕ preempting: она короткая (5ч), лочить весь день под 5ч
# излишне. ОПЭ конкурирует за часы дня обычным путём, leftover уходит на
# анализ младшей задачи (bug 2 fix — last-day spillover).
PREEMPTING_PHASES: set = set()

# Допустимые роли исполнителя для аналитической фазы.
ANALYST_ROLES = {
    "аналитик", "analyst", "an",
    "рп", "rp",
    "консультант", "consultant",
}
# Роли пула разработки.
DEV_ROLES = {"разработчик", "developer", "dev", "программист"}


WorkGroup = str | tuple[str, ...]


def work_group_ids(group: WorkGroup) -> tuple[str, ...]:
    return (group,) if isinstance(group, str) else group


def resource_group(
    people: People, records: dict[str, ss.Records], start: date, end: date,
) -> WorkGroup | None:
    """Планировщик и диаграмма используют одних и тех же участников проекта."""
    ids = people.subgroup_ids
    if ids is not None:
        if not ids:
            return None
        return ids[0] if len(ids) == 1 else tuple(ids)
    return ss.work_group(
        people.subgroup_id, records.get(people.assignee_employee_id or "", []), start, end,
    )


class ProjectPinConflict(ValueError):
    """Перенос ручной раскладки требует решения руководителя."""


@dataclass(frozen=True)
class ResourceItem:
    """Данные команды отдельно от общей инициативы и её часов в сценарии."""

    people: People
    priority: Optional[int]
    jira_item: Optional[BacklogItem]


def resource_items(db: Session, plan: ResourcePlan, items: List[BacklogItem]) -> Dict[str, ResourceItem]:
    """Расчёт и диаграмма используют квартал плана и зафиксированные решения утверждённой версии."""
    period = project_period(plan)
    sources = team_sources(db, plan.team, items, period=period, historical=True)
    frozen = approved_projects(db, plan.scenario_id, plan.team)
    ranks = team_priorities(db, [it.issue_id for it in items if it.issue_id], plan.team, period)
    return {
        it.id: ResourceItem(
            frozen[it.id].people if it.id in frozen else people_for(it, sources),
            frozen[it.id].priority if it.id in frozen else ranks.get(it.issue_id, it.priority),
            jira_source(it, sources),
        )
        for it in items
    }


def queue_positions(
    db: Session, plan: ResourcePlan, items: List[BacklogItem], context: Dict[str, ResourceItem],
) -> Dict[str, int]:
    """Сначала порядок сценария. Для старых строк без порядка — приоритет."""
    positions = dict(db.execute(
        select(ScenarioAllocation.backlog_item_id, ScenarioAllocation.sort_order).where(
            ScenarioAllocation.scenario_id == plan.scenario_id,
            ScenarioAllocation.included_flag.is_(True),
        )
    ).all()) if plan.scenario_id else {}

    def key(item: BacklogItem):
        order = positions.get(item.id)
        priority = context[item.id].priority
        # Шкала 1..10. У проектов первый номер высший, у старых идей — десятый.
        project = item.issue and (
            _initiative(item.issue) or (item.issue.issue_type in EPICS and item.issue.parent_id)
        )
        if priority is not None and not project:
            priority = 11 - priority
        return (order is None, order, priority is None, priority, item.title, item.id)

    return {item.id: i for i, item in enumerate(sorted(items, key=key), 1)}


def opo_part(role: Optional[str]) -> str:
    """Часть ОПЭ по роли исполнителя: «analyst» — аналитик, РП, консультант,
    «dev» — остальные.

    У двух частей ОПЭ один номер части; часть хранится у строки. Роль — запасной
    способ для старых строк без сохранённой части (см. _opo_part_of).
    """
    return "analyst" if (role or "").lower() in ANALYST_ROLES else "dev"


def _opo_part_of(
    employee_id: Optional[str],
    role: Optional[str],
    own_analyst: Optional[str],
    own_dev: Optional[str],
) -> str:
    """Часть ОПЭ, закреплённая за человеком: сначала по человеку, потом по роли.

    ``own_analyst`` / ``own_dev`` — исполнители анализа и разработки задачи,
    которые сами встают на свою часть ОПЭ. Человек — один из них (и не оба
    сразу) — его часть. Иначе — по роли (opo_part): в команде без аналитиков
    анализ и часть ОПЭ аналитика ведёт человек без роли, и по роли его часть
    приняли бы за часть разработчика.
    """
    if employee_id == own_analyst and employee_id != own_dev:
        return "analyst"
    if employee_id == own_dev and employee_id != own_analyst:
        return "dev"
    return opo_part(role)

# Phase 3: маппинг phase → (поле duration_days, поле involvement) в BacklogItem.
PHASE_DURATION_FIELDS: Dict[str, Tuple[str, str]] = {
    "analyst": ("duration_analyst_days", "involvement_analyst"),
    "dev":     ("duration_dev_days",     "involvement_dev"),
    "qa":      ("duration_qa_days",      "involvement_qa"),
    "opo":     ("duration_launch_days",  "involvement_launch"),
}

def _resolve_phase_calendar_days(
    item: "BacklogItem", phase: str, hours: float
) -> Tuple[float, bool]:
    """Вычислить длину фазы в календарных рабочих днях.

    Возвращает (cal_days, jira_field_set).
    jira_field_set=True если duration_days или involvement задан явно (из Jira).

    Fallback-цепочка:
      1. duration_<phase>_days (из Jira) — используется напрямую.
      2. estimate_hours / (involvement × 8) — если задана занятость.
      3. estimate_hours / 8 — базовый fallback.
    """
    dur_field, inv_field = PHASE_DURATION_FIELDS.get(phase, (None, None))
    if dur_field:
        dur = getattr(item, dur_field, None)
        if dur:
            return float(dur), True
    inv: float = 1.0
    jira_inv_set = False
    if inv_field:
        raw_inv = getattr(item, inv_field, None)
        if raw_inv:
            inv = float(raw_inv)
            jira_inv_set = True
    return max(1.0, hours / max(0.1, inv * 8.0)), jira_inv_set


def _resolve_parallel_count_legacy(item: "BacklogItem", phase: str) -> int:
    """Per-phase parallel count для legacy compute_schedule.

    Разрешение: item override → project default → 1.
    ОПЭ не параллелится (возвращает 1).
    """
    field = f"parallel_count_{phase}"
    if field not in ("parallel_count_analyst", "parallel_count_dev", "parallel_count_qa"):
        return 1
    n_item = getattr(item, field, None)
    if n_item and int(n_item) > 0:
        return int(n_item)
    proj = item.project if item else None
    n_proj = getattr(proj, field, None) if proj else None
    if n_proj and int(n_proj) > 0:
        return int(n_proj)
    return 1


def _placed_hours(a: ResourcePlanAssignment, unlaid: set) -> float:
    """Часы строки, реально разложенные по дням; без раскладки — объём строки.

    Строка из ``unlaid`` — сдвиг по предшественникам не нашёл ей ни одного
    дня и снял раскладку — без раскладки не размещена вовсе.
    """
    if a.daily_hours_json:
        try:
            return sum(float(v) for v in json.loads(a.daily_hours_json).values())
        except (ValueError, TypeError, AttributeError):
            pass
    if a.id in unlaid:
        return 0.0
    return float(a.hours_allocated or 0.0)


def _is_continuation(
    pred: ResourcePlanAssignment, succ: ResourcePlanAssignment
) -> bool:
    """Связь «часть → следующая часть» одной фазы одной задачи у одного человека.

    Такая часть — продолжение предыдущей: берёт остаток дня, в который та
    кончилась. Раньше она ждала следующего дня, остаток забирала младшая
    задача и шла параллельно раздробленной фазе. Тестирование (без
    сотрудника) продолжением не бывает.
    """
    return (
        pred.employee_id is not None
        and pred.employee_id == succ.employee_id
        and pred.backlog_item_id == succ.backlog_item_id
        and pred.phase == succ.phase
        and (pred.part_number or 1) < (succ.part_number or 1)
    )


def _earliest_after(
    pred: ResourcePlanAssignment, succ: ResourcePlanAssignment
) -> date:
    """Самый ранний старт ``succ`` по связи с ``pred`` (у ``pred`` есть конец).

    Продолжение — в день конца предшественника, остальные связи — со
    следующего дня.
    """
    assert pred.end_date is not None
    if _is_continuation(pred, succ):
        return pred.end_date
    return pred.end_date + timedelta(days=1)


def lock_plan(db: Session, plan_id: str) -> None:
    """Взять строку плана «на запись» до конца транзакции: правки и пересчёты
    одного плана идут по очереди.

    Два одновременных пересчёта удаляли и вставляли одни и те же назначения —
    на PostgreSQL взаимная блокировка или задвоенные строки. Вызывать первым
    запросом транзакции, до чтения назначений плана. SQLite блокировок строк
    не знает — там запрос идёт без неё.
    """
    db.execute(
        select(ResourcePlan.id).where(ResourcePlan.id == plan_id).with_for_update()
    ).first()


def _iter_days(start: date, end: date):
    """Дни отрезка включительно."""
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)


def _advance_working_days(start: date, days: int) -> date:
    """Вернуть дату через N рабочих дней начиная с start (включительно).

    Упрощённый расчёт без учёта праздников (только Пн–Пт). Используется
    для вычисления end-cursor при duration_days / parallel_count.
    """
    n = max(1, int(days))
    d = start
    counted = 0
    while counted < n:
        if d.weekday() < 5:
            counted += 1
            if counted < n:
                d += timedelta(days=1)
        else:
            d += timedelta(days=1)
    return d


class ResourcePlanningService:
    def __init__(self, db: Session):
        self.db = db
        self._last_leveling_events: List = []
        # Квартал плана не раньше отсечки ОПЭ → фаза не планируется, её часы
        # вливаются в Анализ и Разработку (см. app/services/opo_policy.py).
        self._opo_off = False
        # Вовлечённость по ролям из справочника команды: подставляется там,
        # где у задачи своё значение не задано.
        self._involvement_defaults: Dict[str, float] = {}
        # Личная вовлечённость людей плана на квартал плана: сотрудник → значение.
        # Главнее задачи и справочника (см. app/services/personal_settings.py).
        self._personal_involvement: Dict[str, float] = {}

    @staticmethod
    def _daily_role_capacity(
        avail_hours: float,
        involvement: Optional[float],
        parallel_count: int,
    ) -> float:
        """Дневная ёмкость роли в фазе.

        avail_hours — доступно_по_календарю_сотрудника (производственный
        календарь минус отсутствия и блокировки).
        involvement — коэф вовлечённости (0..1). None → 1.0 (legacy для
        задач без Jira-данных, ёмкость не урезается).
        parallel_count — число параллельных исполнителей этой роли (>=1).
        """
        inv = 1.0 if involvement is None else max(0.0, min(1.0, involvement))
        return avail_hours * inv * max(1, parallel_count)

    def _involvement_for_phase(
        self, item: BacklogItem, phase: str, employee_id: Optional[str] = None,
    ) -> Optional[float]:
        """Коэф вовлечённости фазы: личная вовлечённость исполнителя
        ``employee_id`` на квартал плана, иначе своё значение задачи, иначе
        справочник команды. Фаза без исполнителя (тестирование) — без личной."""
        return effective_for_phase(
            item,
            phase,
            self._involvement_defaults,
            self._personal_involvement.get(employee_id) if employee_id else None,
        )

    def build_availability(
        self,
        employees: List[Employee],
        start: date,
        end: date,
        blocked: Optional[Dict[str, Dict[date, sb.BlockHit]]] = None,
        team: Optional[str] = None,
        borrowed: Optional[set] = None,
    ) -> Dict[str, Dict[date, float]]:
        """Returns {employee_id: {date: available_hours}}.

        available_hours = production calendar hours if working day,
        0.0 if weekend/holiday/absence/blocked period.

        ``blocked`` — заблокированные дни (см. `scheduled_blocks`):
        {сотрудник: {день: период}}; пусто — без периодов.

        ``team`` задан → дни вне периода участия в этой команде тоже нулевые:
        пришедший в середине квартала не получает работу до своей даты входа,
        выбывший — после даты ухода.

        ``borrowed`` — привлечённые из других команд: для них дни вне команды
        плана — норма, а не простой.
        """
        emp_ids = [e.id for e in employees]
        borrowed_set = borrowed or set()
        member_spans = (
            tm.member_intervals(self.db, [team], start, end) if team else {}
        )

        # Production calendar — only anomaly days are stored
        cal_rows = (
            self.db.execute(
                select(ProductionCalendarDay).where(
                    and_(
                        ProductionCalendarDay.date >= start,
                        ProductionCalendarDay.date <= end,
                    )
                )
            )
            .scalars()
            .all()
        )
        # is_workday=True means hours>0 (перенесённый рабочий день или сокращённый);
        # is_workday=False means hours=0 (праздник / нерабочий перенос).
        cal: Dict[date, float] = {row.date: row.hours for row in cal_rows}

        # Absences
        absences = (
            self.db.execute(
                select(Absence).where(
                    and_(
                        Absence.employee_id.in_(emp_ids),
                        Absence.start_date <= end,
                        Absence.end_date >= start,
                    )
                )
            )
            .scalars()
            .all()
        )
        absent_days: Dict[str, set] = defaultdict(set)
        for a in absences:
            d = max(a.start_date, start)
            while d <= min(a.end_date, end):
                absent_days[a.employee_id].add(d)
                d += timedelta(days=1)

        blocked_map = blocked or {}

        # Build result
        result: Dict[str, Dict[date, float]] = {}
        for emp in employees:
            daily: Dict[date, float] = {}
            spans = member_spans.get(emp.id, []) if team else []
            d = start
            while d <= end:
                out_of_team = (
                    bool(team)
                    and emp.id not in borrowed_set
                    and not tm.day_in_intervals(d, spans)
                )
                if (
                    out_of_team
                    or d in absent_days[emp.id]
                    or d in blocked_map.get(emp.id, ())
                ):
                    daily[d] = 0.0
                else:
                    cal_hours = cal.get(d, None)
                    if cal_hours is None:
                        # No anomaly record → default weekday logic
                        cal_hours = DEFAULT_HOURS_PER_DAY if d.weekday() < 5 else 0.0
                    daily[d] = cal_hours
                d += timedelta(days=1)
            result[emp.id] = daily
        return result

    def _extend_window_for_hours(
        self,
        start_date: date,
        hours: float,
        involvement: float,
        q_end: date,
        employee_id: Optional[str] = None,
    ) -> tuple[date, str]:
        """Расширить окно вправо так, чтобы вместить ``hours`` часов работы.

        Greedy-заполнение по дням: для каждого дня вычисляется база
        (праздник/перенос/сокращённый день — из производственного календаря,
        иначе ``DEFAULT_HOURS_PER_DAY`` в будни, 0 в выходные), затем
        умножается на ``involvement``. На день берётся
        ``min(remaining_hours, day_cap)``. Дни с ``cap == 0`` пропускаются.

        Если задан ``employee_id`` — дни из ``Absence`` сотрудника,
        пересекающиеся с окном, считаются нулевыми (как выходные). Иначе
        scheduler положит часы на отпуск, и день покажет план=0 vs факт=cap
        (перегруз 5600%).

        Возвращает ``(last_filled_day, daily_hours_json)`` — последний день,
        в который что-то было записано, и JSON-строку
        ``{iso_date: hours, ...}``. Если в окне ``[start_date, q_end]`` нет
        рабочих дней или ``hours <= 0`` — возвращает ``(start_date, "{}")``.
        """
        if hours <= 0.001 or start_date > q_end:
            return start_date, "{}"

        # Загружаем аномалии календаря один раз на всё окно.
        cal_rows = (
            self.db.execute(
                select(ProductionCalendarDay).where(
                    and_(
                        ProductionCalendarDay.date >= start_date,
                        ProductionCalendarDay.date <= q_end,
                    )
                )
            )
            .scalars()
            .all()
        )
        cal: Dict[date, float] = {row.date: row.hours for row in cal_rows}

        # Отсутствия конкретного сотрудника в окне → дни с cap=0.
        absent_days: set[date] = set()
        if employee_id:
            absences = (
                self.db.execute(
                    select(Absence).where(
                        and_(
                            Absence.employee_id == employee_id,
                            Absence.start_date <= q_end,
                            Absence.end_date >= start_date,
                        )
                    )
                )
                .scalars()
                .all()
            )
            for ab in absences:
                d = max(ab.start_date, start_date)
                end_overlap = min(ab.end_date, q_end)
                while d <= end_overlap:
                    absent_days.add(d)
                    d += timedelta(days=1)

        inv = max(0.0, min(1.0, involvement))
        remaining = float(hours)
        daily: Dict[str, float] = {}
        last_filled = start_date
        cursor = start_date
        while remaining > 0.001 and cursor <= q_end:
            if cursor in absent_days:
                cursor += timedelta(days=1)
                continue
            cal_hours = cal.get(cursor)
            if cal_hours is None:
                cal_hours = DEFAULT_HOURS_PER_DAY if cursor.weekday() < 5 else 0.0
            day_cap = cal_hours * inv
            if day_cap > 0.0:
                take = min(remaining, day_cap)
                daily[cursor.isoformat()] = take
                remaining -= take
                last_filled = cursor
            cursor += timedelta(days=1)

        if not daily:
            return start_date, "{}"
        return last_filled, json.dumps(daily)

    # ------------------------------------------------------------------
    # Schedule computation
    # ------------------------------------------------------------------

    def compute_schedule(self, plan_id: str) -> None:
        """Рассчитать расписание фаз для всех инициатив плана.

        Семантика pin-флагов:
        - `pinned_start` / `pinned_split` → даты/раскладка зафиксированы:
          строка не удаляется и не пересчитывается, бар остаётся в выбранном
          окне. Исключение — задача ушла из сценария: её строки удаляются.
        - `pinned_employee` → зафиксирован только сотрудник; строка удаляется
          и пересоздаётся, но `pinned_map` сохраняет выбор исполнителя, а флаг
          восстанавливается на одноимённой фазе после пересчёта. Даты считаются
          заново — чтобы расписание реагировало на снятие предшественников и
          доступность исполнителя.
        """
        lock_plan(self.db, plan_id)
        plan = self.db.get(ResourcePlan, plan_id)
        if not plan:
            raise ValueError(f"ResourcePlan {plan_id} not found")
        self._load_plan_context(plan)

        items = self._load_items(plan)
        context = resource_items(self.db, plan, items)
        queue = queue_positions(self.db, plan, items, context)
        items.sort(key=lambda it: queue[it.id])
        alloc_by_item = self._load_alloc_by_item(plan)
        self._retain_project_pins(plan, items, alloc_by_item)
        # Задача ушла из сценария (сняли «В план», выключили в сценарии) —
        # её строки, даже закреплённые, больше не план и никого не занимают.
        # Убираем до снимков ниже: закреп исполнителя ушедшей задачи не
        # должен тянуть его в план привлечённым.
        self.db.execute(
            ResourcePlanAssignment.__table__.delete().where(
                ResourcePlanAssignment.plan_id == plan_id,
                ResourcePlanAssignment.backlog_item_id.not_in([bi.id for bi in items]),
            )
        )

        # Снимок логических ключей рёбер до удаления назначений (CASCADE
        # предшественников). После пересоздания назначений рёбра восстанавливаются
        # по (item_id, phase, part_number, employee_id).
        pred_snapshot = self._snapshot_predecessors(plan_id)

        # Какие (item_id, phase) имеют входящие рёбра в снапшоте. Используется
        # вместе с `user_touched_items_snapshot`: для user-touched инициатив
        # фаза без входящих рёбер игнорирует phase_end внутри PHASE_ORDER и
        # стартует с q_start — пользователь явно убрал предшественника,
        # значит должна искать ресурс с начала квартала.
        phases_with_inbound_pred: set[Tuple[str, str]] = {
            (succ_key[0], succ_key[1]) for succ_key, _ in pred_snapshot
        }

        # Снимок инициатив, где пользователь явно правил предшественников
        # (флаг `predecessors_user_set` хотя бы у одной фазы). Удаляемые
        # назначения теряют флаг → запоминаем на уровне инициативы и
        # передаём в default-seeder.
        user_touched_items_snapshot: set[str] = {
            r[0]
            for r in self.db.execute(
                select(ResourcePlanAssignment.backlog_item_id)
                .where(
                    ResourcePlanAssignment.plan_id == plan_id,
                    ResourcePlanAssignment.predecessors_user_set == True,  # noqa: E712
                )
                .distinct()
            ).all()
        }

        # Семантика флагов:
        #   pinned_start / pinned_split — фиксируют ДАТЫ/раскладку: фаза не
        #     пересчитывается, бар остаётся в выбранном окне.
        #   pinned_employee — фиксирует только СОТРУДНИКА: даты считаются
        #     заново, чтобы расписание реагировало на снятие предшественников
        #     и доступность исполнителя.
        # Поэтому date-pinned строки сохраняем целиком, а employee-only —
        # удаляем и пересоздаём; map исполнителей + флаг pinned_employee
        # снимаем в снапшоты заранее.
        pinned_existing = list(
            self.db.execute(
                select(ResourcePlanAssignment).where(
                    ResourcePlanAssignment.plan_id == plan_id,
                    or_(
                        ResourcePlanAssignment.pinned_start == True,  # noqa: E712
                        ResourcePlanAssignment.pinned_split == True,  # noqa: E712
                    ),
                )
            ).scalars()
        )
        # pinned_map — выбор сотрудника для любых пин-флагов (date или employee).
        pinned_emp_rows = self.db.execute(
            select(
                ResourcePlanAssignment.backlog_item_id,
                ResourcePlanAssignment.phase,
                ResourcePlanAssignment.part_number,
                ResourcePlanAssignment.employee_id,
            ).where(
                ResourcePlanAssignment.plan_id == plan_id,
                or_(
                    ResourcePlanAssignment.pinned_employee == True,  # noqa: E712
                    ResourcePlanAssignment.pinned_start == True,  # noqa: E712
                    ResourcePlanAssignment.pinned_split == True,  # noqa: E712
                ),
                ResourcePlanAssignment.employee_id.is_not(None),
            )
        ).all()
        pinned_map: Dict[Tuple[str, str, int], str] = {
            (r[0], r[1], r[2]): r[3] for r in pinned_emp_rows
        }
        # Снимок (item_id, phase) с employee-pin независимо от других флагов —
        # после пересоздания восстановим флаг pinned_employee. Иначе сценарий
        # «pinned_employee + pinned_start → пользователь снимает date-pin →
        # recompute» теряет pinned_employee (раньше выпадал из снапшота из-за
        # фильтра pinned_start == False).
        # ОПЭ сюда не входит: её части у разных людей, закреп — у своей части
        # (см. opo_emp_pins ниже).
        pinned_employee_phase_snapshot: set[Tuple[str, str]] = {
            (r[0], r[1])
            for r in self.db.execute(
                select(
                    ResourcePlanAssignment.backlog_item_id,
                    ResourcePlanAssignment.phase,
                )
                .where(
                    ResourcePlanAssignment.plan_id == plan_id,
                    ResourcePlanAssignment.pinned_employee == True,  # noqa: E712
                    ResourcePlanAssignment.phase != "opo",
                )
                .distinct()
            ).all()
        }
        # Закреп исполнителя части ОПЭ без даты:
        # {задача: [(сотрудник, роль, сохранённая часть)]}. Часть хранится у
        # строки; у старых строк без неё её узнаёт расчёт — см. _opo_part_of.
        # Части, закреплённые по дате, остаются строками в pinned_existing.
        opo_emp_pins: Dict[
            str, List[Tuple[str, Optional[str], Optional[str]]]
        ] = defaultdict(list)
        for item_id, emp_id, role, stored_part in self.db.execute(
            select(
                ResourcePlanAssignment.backlog_item_id,
                ResourcePlanAssignment.employee_id,
                Employee.role,
                ResourcePlanAssignment.opo_part,
            )
            .join(Employee, Employee.id == ResourcePlanAssignment.employee_id)
            .where(
                ResourcePlanAssignment.plan_id == plan_id,
                ResourcePlanAssignment.phase == "opo",
                ResourcePlanAssignment.pinned_employee == True,  # noqa: E712
                ResourcePlanAssignment.pinned_start == False,  # noqa: E712
                ResourcePlanAssignment.pinned_split == False,  # noqa: E712
            )
        ).all():
            opo_emp_pins[item_id].append((emp_id, role, stored_part))

        self.db.execute(
            ResourcePlanAssignment.__table__.delete().where(
                ResourcePlanAssignment.plan_id == plan_id,
                ResourcePlanAssignment.pinned_start == False,  # noqa: E712
                ResourcePlanAssignment.pinned_split == False,  # noqa: E712
            )
        )

        if not items:
            # Раскладывать нечего — прежние конфликты больше ни о чём.
            self._persist_conflicts(plan_id, [])
            plan.status = "ready"
            plan.computed_at = datetime.utcnow()
            plan.external_fingerprint = self._team_fingerprint(plan)
            self.db.commit()
            return

        q_start, q_end, q_end_extended = self._quarter_bounds_extended(plan)
        # q_end_extended = q_end + 1 месяц — буфер spillover. Assignments
        # с seg_end > q_end (строгий конец квартала) получают out_of_quarter=True.
        employees = self._load_employees(plan)
        team_employees = list(employees)
        # Привлечённые: закреплены вручную, стоят «Разработчиком» в Jira,
        # выбраны исполнителем строки в сценарии вручную или стоят в колонке
        # «Разработчик» сценария, но в команде плана не состояли ни дня квартала.
        # У общего проекта поиск по всей ветке забирал разработчика другой команды.
        source_devs = jira_developers_for_items(
            self.db, [r.jira_item for r in context.values() if r.jira_item], q_start, q_end
        )
        jira_dev = {
            iid: source_devs[r.jira_item.id]
            for iid, r in context.items() if r.jira_item and r.jira_item.id in source_devs
        }
        manual_executors = {
            r.people.assignee_employee_id for r in context.values()
            if r.people.assignee_manual and r.people.assignee_employee_id
        }
        manual_developers = {
            r.people.developer_employee_id for r in context.values() if r.people.developer_employee_id
        }
        team_ids = {e.id for e in team_employees}
        # Закреплённые — по всем строкам: у двух частей ОПЭ один ключ в pinned_map.
        pinned_ids = {r[3] for r in pinned_emp_rows}
        borrowed_rows = self._load_borrowed(
            (pinned_ids | set(jira_dev.values()) | manual_executors | manual_developers)
            - team_ids
        )
        borrowed = {e.id for e in borrowed_rows}
        employees = team_employees + borrowed_rows
        # Личная вовлечённость людей плана на квартал плана — одним чтением.
        plan_quarter = cto.quarter_num(plan.quarter)
        if plan.year and plan_quarter:
            self._personal_involvement = {
                eid: s.involvement
                for eid, s in personal_for(
                    self.db, [e.id for e in employees], plan.year, plan_quarter
                ).items()
                if s.involvement is not None
            }
        if not employees:
            # Фазы положить не на кого: план остаётся пустым, а причину
            # называют командные «Нет аналитика» / «Нет разработчика» вместо
            # прежних конфликтов.
            from app.services.conflict_aggregator import aggregate_conflicts

            self._last_leveling_events = []
            self._persist_conflicts(
                plan_id,
                aggregate_conflicts(
                    self._build_conflict_dicts(plan, pinned_existing, [], q_end),
                    db_session=self.db,
                ),
            )
            plan.status = "ready"
            plan.computed_at = datetime.utcnow()
            plan.external_fingerprint = cto.fingerprint([])
            self.db.commit()
            return

        # Заблокированные дни: периоды команды плана у её людей и периоды
        # основной команды каждого человека (закрывают день и в чужих планах).
        blocked = sb.resolve_blocked_days(
            self.db, employees, q_start, q_end_extended, plan.team
        )
        raw_avail = self.build_availability(
            employees, q_start, q_end_extended, blocked,
            team=plan.team, borrowed=borrowed,
        )
        # Часы, забронированные на этих людей опорными планами других команд,
        # раскладка не трогает — как и долю прочих работ по вовлечённости
        # брони (90% → ещё 10% дня занято). Сначала домашняя команда: своему
        # сотруднику вычитаются только брони команд, где он тоже состоит, —
        # команда, взявшая его к себе, подстраивается сама. Привлечённому — все.
        subtracted = self._subtracted_bookings(
            plan, employees, borrowed, q_start, q_end_extended
        )
        # Прочие работы у человека каждый рабочий день. Тем, кого план уступает
        # (привлечённым и тем, у кого команда плана не основная), их доля по
        # справочнику домашней команды вычитается и в дни без броней: день
        # целиком другой команде не отдаётся.
        yielding = borrowed | cto.guest_ids(
            self.db, plan.team, q_start, q_end, [e.id for e in employees]
        )
        base_share = cto.base_other_share(
            self.db,
            [e for e in employees if e.id in yielding],
            plan.year,
            cto.quarter_num(plan.quarter),
        )
        external = cto.busy_hours(subtracted, raw_avail, base_share)
        avail = cto.subtract_occupancy(raw_avail, external)

        # Календарь рабочих часов БЕЗ сотрудника — для фазы QA (часы-only,
        # без employee_id). Используется чтобы пропускать выходные/праздники
        # при раскладке часов QA, иначе фаза «теряет» часы, попавшие на
        # нерабочие дни (см. баг ITL-304: 20 ч QA, окно Чт-Вс → 14.4 ч).
        qa_cal_rows = (
            self.db.execute(
                select(ProductionCalendarDay).where(
                    and_(
                        ProductionCalendarDay.date >= q_start,
                        ProductionCalendarDay.date <= q_end_extended,
                    )
                )
            )
            .scalars()
            .all()
        )
        qa_cal_anomalies = {row.date: row.hours for row in qa_cal_rows}
        def _qa_daily_hours(d: date) -> float:
            h = qa_cal_anomalies.get(d)
            if h is None:
                return DEFAULT_HOURS_PER_DAY if d.weekday() < 5 else 0.0
            return h

        # Снимок изначальной доступности (до любого расхода) — нужен для
        # split-логики `_allocate_hours`: отличаем «день занят preempting-фазой»
        # от «день недоступен по календарю». Глубокая копия по дням.
        original_avail: Dict[str, Dict[date, float]] = {
            eid: dict(days) for eid, days in avail.items()
        }

        # Дни, занятые preempting-фазами (см. PREEMPTING_PHASES) — заполняются
        # по ходу планирования. Если такой день попадает внутрь обычной фазы
        # младшей задачи — фаза разрывается на видимые куски.
        preempt_locked: Dict[str, set] = {eid: set() for eid in avail.keys()}

        emp_group, item_group = self._subgroup_context(
            plan, employees, items, q_start, q_end, context=context
        )
        # Потолок «свои не влезают» — ёмкость сотрудника внутри квартала.
        quarter_capacity = {
            eid: sum(h for d, h in days.items() if q_start <= d <= q_end)
            for eid, days in avail.items()
        }
        assignments_by_role = self._assign_employees(
            items,
            employees,
            pinned=pinned_map,
            alloc_by_item=alloc_by_item,
            emp_group=emp_group,
            item_group=item_group,
            capacity=quarter_capacity,
            jira_dev=jira_dev,
            borrowed=borrowed,
            context=context,
        )

        # Mutable remaining hours copy
        remaining: Dict[str, Dict[date, float]] = {
            eid: dict(days) for eid, days in avail.items()
        }

        # Закреплённая дата — только начало. Часы такой фазы раскладывает тот
        # же раскладчик, что и остальные фазы, с этой даты по свободным окнам:
        # календарь, отсутствия, блокировки, дни вне команды, брони других
        # команд (сначала домашняя команда) и уже разложенные закреплённые
        # фазы этого плана. Поверх чужой работы фаза не встаёт — полоса
        # начнётся с первого свободного дня. Старшие по приоритету задачи
        # занимают дни первыми. pinned_split — только структурный маркер: его
        # часы разложит отдельный проход после сдвига по связям.
        # ``unlaid`` — строки, которым не нашлось ни одного дня: их часы не
        # размещены, это увидит конфликт «Часы не размещены». Раскладка у них
        # пустая ("{}"), а не отсутствует (None): «поровну по дням полосы»
        # читатели раскладывают только старые строки совсем без раскладки,
        # иначе все часы не размещённой фазы легли бы в день её начала.
        unlaid: set = set()
        item_rank = {it.id: i for i, it in enumerate(items)}
        pinned_start_rows = sorted(
            (x for x in pinned_existing if x.pinned_start),
            key=lambda x: (
                item_rank.get(x.backlog_item_id, len(item_rank)),
                PHASE_ORDER.index(x.phase) if x.phase in PHASE_ORDER else len(PHASE_ORDER),
                x.part_number,
                x.id,
            ),
        )
        for a in pinned_start_rows:
            if not a.start_date or not a.hours_allocated or a.hours_allocated <= 0:
                continue
            bi = self.db.get(BacklogItem, a.backlog_item_id)
            inv = self._involvement_for_phase(bi, a.phase, a.employee_id) if bi else None
            if a.employee_id is None:
                # Тестирование — без сотрудника: часы по рабочим дням календаря.
                new_end, daily_json = self._extend_window_for_hours(
                    start_date=a.start_date,
                    hours=float(a.hours_allocated),
                    involvement=inv or 1.0,
                    q_end=q_end_extended,
                )
                a.end_date = new_end
                a.daily_hours_json = daily_json
                if daily_json == "{}":
                    unlaid.add(a.id)
                a.out_of_quarter = new_end > q_end
                continue
            if a.employee_id not in remaining:
                continue
            day_cap = self._daily_role_capacity(
                avail_hours=8.0,
                involvement=inv,
                parallel_count=_resolve_parallel_count_legacy(bi, a.phase) if bi else 1,
            )
            _, daily = self._allocate_hours_with_breakdown(
                a.employee_id,
                float(a.hours_allocated),
                a.start_date,
                q_end_extended,
                remaining,
                daily_capacity=day_cap,
                preempt_locked=preempt_locked,
                original_capacity=original_avail,
            )
            if daily:
                a.end_date = max(daily)
                a.daily_hours_json = json.dumps(
                    {d.isoformat(): h for d, h in sorted(daily.items())}
                )
            else:
                a.end_date = a.start_date
                a.daily_hours_json = "{}"
                unlaid.add(a.id)
            # Окно — до q_end_extended (буфер spillover), флаг out_of_quarter —
            # относительно строгого q_end.
            a.out_of_quarter = a.end_date > q_end
            # Закреплённые preempting-фазы тоже разрывают чужие фазы.
            if a.phase in PREEMPTING_PHASES:
                locked_set = preempt_locked.setdefault(a.employee_id, set())
                d_lock = a.start_date
                while d_lock <= a.end_date:
                    locked_set.add(d_lock)
                    d_lock += timedelta(days=1)

        new_assignments: List[ResourcePlanAssignment] = list(pinned_existing)
        # {(item_id, phase): {роль: часы, на которые не нашлось исполнителя}} —
        # для конфликта о неразмещённых часах.
        unstaffed: Dict[Tuple[str, str], Dict[str, float]] = defaultdict(dict)

        # Скип фаз/частей которые уже зафиксированы pin'ом
        pinned_phase_keys = {
            (a.backlog_item_id, a.phase) for a in pinned_existing
        }
        # В плане остались только закреплённые строки, их связи в базе целы:
        # по ним часть раздробленной фазы найдёт свои части-предшественники.
        # Учитываются только уже разложенные в этом пересчёте — у остальных
        # даты прошлого расчёта.
        pinned_by_id = {a.id: a for a in pinned_existing}
        pinned_preds = self._load_predecessors(plan_id)
        laid_pinned = {a.id for a in pinned_start_rows}
        # ОПЭ — две параллельные части у разных людей (аналитик и
        # разработчик). Закреплена одна — вторая раскладывается как обычно,
        # а не пропадает вместе с фазой: {задача: закреплённая часть}.
        opo_pinned_rows: Dict[str, List[ResourcePlanAssignment]] = defaultdict(list)
        for a in pinned_existing:
            if a.phase == "opo":
                opo_pinned_rows[a.backlog_item_id].append(a)
        opo_half_pinned: Dict[str, ResourcePlanAssignment] = {
            item_id: rows[0]
            for item_id, rows in opo_pinned_rows.items()
            if len(rows) == 1 and rows[0].employee_id
        }
        role_of = {e.id: (e.role or "").lower() for e in employees}

        for item in items:
            phase_end: Optional[date] = None
            for phase in PHASE_ORDER:
                hours = self._phase_hours(item, phase, alloc_by_item)
                if hours <= 0:
                    continue

                opo_pinned = opo_half_pinned.get(item.id) if phase == "opo" else None

                earliest_start = max(
                    q_start,
                    (phase_end + timedelta(days=1)) if phase_end else q_start,
                )

                # Пользователь снял предшественников этой фазы → не цепляться
                # к концу предыдущей фазы PHASE_ORDER, искать ресурс с начала
                # квартала. Защищает от автоматического каскада analyst→dev,
                # когда пользователь явно отвязал Разработку от Анализа.
                if (
                    item.id in user_touched_items_snapshot
                    and (item.id, phase) not in phases_with_inbound_pred
                ):
                    earliest_start = q_start

                # Если фаза целиком pinned — её даты как «end» для cascade
                if (item.id, phase) in pinned_phase_keys and opo_pinned is None:
                    phase_pinned = sorted(
                        (
                            a for a in pinned_existing
                            if a.backlog_item_id == item.id and a.phase == phase
                        ),
                        key=lambda x: x.part_number,
                    )
                    # Раздробленная фаза раскладывается здесь, в очереди
                    # приоритета своей задачи, часть за частью. Раньше её
                    # раскладывал только проход после всех задач — на остатки
                    # ёмкости, и задача уезжала за младшие (OS-91446).
                    # Закреплённые по дате части уже разложены выше.
                    # Следующая часть у того же человека — продолжение: с
                    # остатка дня, в который кончилась предыдущая.
                    done_parts: List[ResourcePlanAssignment] = []
                    for a in phase_pinned:
                        if a.pinned_split and not a.pinned_start and a.hours_allocated:
                            # Часть ждёт свои части-предшественники, а не всю
                            # предыдущую фазу: ветки раздробленных фаз идут
                            # параллельно (разработка 1 — за анализом 1).
                            pred_starts = [
                                _earliest_after(pinned_by_id[pid], a)
                                for pid in pinned_preds.get(a.id, [])
                                if pid in laid_pinned and pinned_by_id[pid].end_date
                            ]
                            part_start = (
                                max(q_start, max(pred_starts))
                                if pred_starts
                                else max(
                                    [earliest_start]
                                    + [_earliest_after(p, a) for p in done_parts]
                                )
                            )
                            inv = self._involvement_for_phase(item, phase, a.employee_id)
                            if a.employee_id is None:
                                # Тестирование — без сотрудника: по календарю.
                                new_end, daily_json = self._extend_window_for_hours(
                                    start_date=part_start,
                                    hours=float(a.hours_allocated),
                                    involvement=inv or 1.0,
                                    q_end=q_end_extended,
                                )
                                a.daily_hours_json = daily_json
                                if daily_json == "{}":
                                    unlaid.add(a.id)
                                else:
                                    a.start_date = date.fromisoformat(
                                        min(json.loads(daily_json))
                                    )
                                    a.end_date = new_end
                                    a.out_of_quarter = new_end > q_end
                                    laid_pinned.add(a.id)
                            elif a.employee_id in remaining:
                                _, daily = self._allocate_hours_with_breakdown(
                                    a.employee_id,
                                    float(a.hours_allocated),
                                    part_start,
                                    q_end_extended,
                                    remaining,
                                    daily_capacity=self._daily_role_capacity(
                                        avail_hours=8.0,
                                        involvement=inv,
                                        parallel_count=_resolve_parallel_count_legacy(
                                            item, phase
                                        ),
                                    ),
                                    preempt_locked=preempt_locked,
                                    original_capacity=original_avail,
                                )
                                if daily:
                                    a.start_date = min(daily)
                                    a.end_date = max(daily)
                                    a.daily_hours_json = json.dumps(
                                        {d.isoformat(): h for d, h in sorted(daily.items())}
                                    )
                                    a.out_of_quarter = a.end_date > q_end
                                    laid_pinned.add(a.id)
                                else:
                                    a.daily_hours_json = "{}"
                                    unlaid.add(a.id)
                        if a.end_date:
                            done_parts.append(a)
                    pe = max(
                        (a.end_date for a in phase_pinned if a.end_date),
                        default=phase_end,
                    )
                    if pe:
                        phase_end = pe
                    continue

                if phase == "qa":
                    # QA — часы-only, без сотрудника. Раскладываем часы по
                    # рабочим дням производственного календаря (выходные и
                    # праздники пропускаем), дневная ёмкость = календарь ×
                    # involvement_qa. Старая логика `ceil(hours/6)` считала
                    # календарными днями и теряла часы, попавшие на выходные;
                    # промежуточный фикс брал 8ч/день и расходился с explain
                    # (там «Доступно» = 8 × involvement_qa = 7.2).
                    qa_inv = self._involvement_for_phase(item, "qa") or 1.0
                    qa_daily: Dict[date, float] = {}
                    remaining_h = hours
                    cursor = earliest_start
                    while remaining_h > 0.001 and cursor <= q_end_extended:
                        cal_h = _qa_daily_hours(cursor)
                        avail_h = cal_h * qa_inv
                        if avail_h > 0:
                            take = min(remaining_h, avail_h)
                            qa_daily[cursor] = take
                            remaining_h -= take
                        cursor += timedelta(days=1)
                    if not qa_daily:
                        phase_end = earliest_start
                        continue
                    seg_start = min(qa_daily.keys())
                    seg_end = max(qa_daily.keys())
                    daily_json = json.dumps(
                        {d.isoformat(): h for d, h in qa_daily.items()}
                    )
                    a = ResourcePlanAssignment(
                        plan_id=plan_id,
                        backlog_item_id=item.id,
                        phase="qa",
                        employee_id=None,
                        part_number=1,
                        hours_allocated=hours,
                        start_date=seg_start,
                        end_date=seg_end,
                        out_of_quarter=(seg_end > q_end),
                        daily_hours_json=daily_json,
                    )
                    new_assignments.append(a)
                    phase_end = seg_end
                    continue

                if phase == "opo":
                    # ОПЭ = 2 параллельные части: аналитик + разработчик.
                    # Гарантируем, что эти части идут на сотрудников из разных пулов
                    # и не совпадают по идентификатору; иначе обе строки бьются
                    # в один и тот же `remaining[emp]` и выглядят как один отрезок.
                    # Пулы запасного выбора — только своя команда; исполнитель
                    # анализа/разработки, пришедший из другой команды, остаётся.
                    opo_analyst_pool = [
                        e.id for e in team_employees
                        if (e.role or "").lower() in ANALYST_ROLES
                    ]
                    opo_dev_pool = [
                        e.id for e in team_employees
                        if (e.role or "").lower() in DEV_ROLES
                    ]
                    analyst_id = assignments_by_role["analyst"].get(item.id)
                    dev_id = assignments_by_role["dev"].get(item.id)
                    analyst_ok = bool(analyst_id) and (
                        analyst_id in opo_analyst_pool or analyst_id in borrowed
                    )
                    dev_ok = bool(dev_id) and (
                        dev_id in opo_dev_pool or dev_id in borrowed
                    )
                    # Исполнители анализа и разработки, которые сами встают на
                    # свою часть ОПЭ (годятся для неё или другого нет): по ним
                    # узнаётся, чья часть закреплена.
                    own_an = analyst_id if analyst_ok or not opo_analyst_pool else None
                    own_dev = dev_id if dev_ok or not opo_dev_pool else None
                    # Часть, закреплённая за человеком без даты, — за ним.
                    # Сначала строки с сохранённой частью, затем старые — им
                    # достаётся часть по человеку, а если она занята — другая.
                    emp_pins: Dict[str, str] = {}
                    for eid, role, stored_part in sorted(
                        opo_emp_pins.get(item.id, []), key=lambda p: p[2] is None
                    ):
                        part = stored_part or _opo_part_of(eid, role, own_an, own_dev)
                        if part in emp_pins:
                            part = "dev" if part == "analyst" else "analyst"
                        emp_pins.setdefault(part, eid)
                    if "analyst" in emp_pins:
                        analyst_id, analyst_ok = emp_pins["analyst"], True
                    if "dev" in emp_pins:
                        dev_id, dev_ok = emp_pins["dev"], True
                    # Одна часть закреплена: её человек занимает свою роль,
                    # вторая часть достаётся другому.
                    pinned_part: Optional[str] = None
                    if opo_pinned is not None:
                        pinned_part = opo_pinned.opo_part or _opo_part_of(
                            opo_pinned.employee_id,
                            role_of.get(opo_pinned.employee_id or ""),
                            own_an,
                            own_dev,
                        )
                        if pinned_part == "analyst":
                            analyst_id, analyst_ok = opo_pinned.employee_id, True
                        else:
                            dev_id, dev_ok = opo_pinned.employee_id, True

                    # Аналитика для ОПЭ — только из аналитического пула.
                    if not analyst_ok and opo_analyst_pool:
                        analyst_id = min(
                            opo_analyst_pool,
                            key=lambda eid: -sum(remaining.get(eid, {}).values()),
                        )

                    # Разработчика для ОПЭ — только из dev пула и обязательно
                    # отличного от аналитика.
                    dev_candidates = [x for x in opo_dev_pool if x != analyst_id]
                    if (not dev_ok or dev_id == analyst_id) and dev_candidates:
                        dev_id = min(
                            dev_candidates,
                            key=lambda eid: -sum(remaining.get(eid, {}).values()),
                        )

                    parts = self._opo_split(item, analyst_id, dev_id, alloc_by_item)
                    last_end: Optional[date] = (
                        opo_pinned.end_date if opo_pinned is not None else None
                    )
                    for role, (emp_id, p_hours) in zip(("analyst", "dev"), parts):
                        if p_hours <= 0 or role == pinned_part:
                            continue
                        if not emp_id:
                            unstaffed[(item.id, "opo")][role] = p_hours
                            continue
                        # Потолок дня — по вовлечённости исполнителя своей части.
                        opo_daily_cap = self._daily_role_capacity(
                            avail_hours=8.0,
                            involvement=self._involvement_for_phase(item, "opo", emp_id),
                            parallel_count=1,
                        )
                        segments, daily = self._allocate_hours_with_breakdown(
                            emp_id, p_hours, earliest_start, q_end_extended, remaining,
                            daily_capacity=opo_daily_cap,
                            preempt_locked=preempt_locked,
                            original_capacity=original_avail,
                        )
                        # ОПЭ — preempting-фаза: помечаем её дни в locked,
                        # чтобы фазы младших задач этого сотрудника разрывались.
                        if "opo" in PREEMPTING_PHASES:
                            locked_set = preempt_locked.setdefault(emp_id, set())
                            for seg_start, seg_end, _h, _p in segments:
                                d_lock = seg_start
                                while d_lock <= seg_end:
                                    locked_set.add(d_lock)
                                    d_lock += timedelta(days=1)
                        for seg_start, seg_end, seg_hours, part_num in segments:
                            seg_daily = {
                                d.isoformat(): h
                                for d, h in daily.items()
                                if seg_start <= d <= seg_end
                            }
                            a = ResourcePlanAssignment(
                                plan_id=plan_id,
                                backlog_item_id=item.id,
                                phase="opo",
                                employee_id=emp_id,
                                part_number=part_num,
                                opo_part=role,
                                hours_allocated=seg_hours,
                                start_date=seg_start,
                                end_date=seg_end,
                                out_of_quarter=(seg_end > q_end),
                                daily_hours_json=json.dumps(seg_daily) if seg_daily else None,
                                # Закреп исполнителя — только у своей части.
                                pinned_employee=emp_pins.get(role) == emp_id,
                            )
                            new_assignments.append(a)
                        if segments:
                            seg_last = segments[-1][1]
                            if last_end is None or seg_last > last_end:
                                last_end = seg_last
                    if last_end:
                        phase_end = last_end
                    continue

                # analyst / dev — обычное allocation для одного сотрудника
                employee_id = assignments_by_role.get(phase, {}).get(item.id)
                if not employee_id:
                    unstaffed[(item.id, phase)][phase] = hours
                    continue

                # Phase 3+4: вычисляем календарную длину фазы с учётом
                # duration_days / involvement / parallel_count.
                cal_days, jira_cal_set = _resolve_phase_calendar_days(item, phase, hours)
                parallel_n = _resolve_parallel_count_legacy(item, phase)
                if parallel_n > 1:
                    jira_cal_set = True
                cal_days = max(1.0, cal_days / max(1, parallel_n))

                # Дневная ёмкость фазы для сотрудника (involvement × parallel).
                phase_involvement = self._involvement_for_phase(item, phase, employee_id)
                phase_daily_cap = self._daily_role_capacity(
                    avail_hours=8.0,
                    involvement=phase_involvement,
                    parallel_count=parallel_n,
                )

                # Phase 3+4: when Jira fields are set, cal_end is authoritative.
                # - Limit alloc_deadline to cal_end so hours don't spill beyond it
                #   (parallel_count shortens; too many hours simply don't fit).
                # - Extend last segment's end_date to cal_end when hours exhaust early
                #   (involvement/duration makes phase longer than hours alone).
                # Without Jira fields — legacy behavior: deadline = q_end.
                # ceil вместо int: cal_days=2.5 должно дать 3 рабочих дня,
                # иначе alloc_deadline урежет часы (20ч/8 = 2.5 → 2 дня → 16ч).
                import math as _math
                cal_end = min(
                    _advance_working_days(earliest_start, int(_math.ceil(cal_days))),
                    q_end_extended,
                )
                alloc_deadline = cal_end if jira_cal_set else q_end_extended

                segments, phase_daily = self._allocate_hours_with_breakdown(
                    employee_id, hours, earliest_start, alloc_deadline, remaining,
                    daily_capacity=phase_daily_cap,
                    preempt_locked=preempt_locked,
                    original_capacity=original_avail,
                )

                # Если жёсткое окно из Jira (duration/involvement) не вмещает
                # ВСЕ часы — добираем остаток до конца расширенного окна. Перегрузку
                # зафиксирует RCPSP-leveler.
                allocated_h = sum(s[2] for s in segments)
                if jira_cal_set and allocated_h + 0.01 < hours:
                    deficit = hours - allocated_h
                    extra_start = (
                        (segments[-1][1] + timedelta(days=1))
                        if segments
                        else earliest_start
                    )
                    extra_segs, extra_daily = self._allocate_hours_with_breakdown(
                        employee_id, deficit, extra_start, q_end_extended, remaining,
                        daily_capacity=phase_daily_cap,
                        preempt_locked=preempt_locked,
                        original_capacity=original_avail,
                    )
                    if extra_segs:
                        # Сливаем в один сегмент start..extra_end с суммарными часами,
                        # чтобы остался единый бар; штриховка покажет пропуски внутри.
                        merged_start = segments[0][0] if segments else extra_segs[0][0]
                        merged_end = extra_segs[-1][1]
                        merged_h = round(allocated_h + sum(s[2] for s in extra_segs), 2)
                        segments = [(merged_start, merged_end, merged_h, 1)]
                        phase_daily.update(extra_daily)

                effective_end = segments[-1][1] if segments else None

                for seg_start, seg_end, seg_hours, part_num in segments:
                    seg_daily = {
                        d.isoformat(): h
                        for d, h in phase_daily.items()
                        if seg_start <= d <= seg_end
                    }
                    a = ResourcePlanAssignment(
                        plan_id=plan_id,
                        backlog_item_id=item.id,
                        phase=phase,
                        employee_id=employee_id,
                        part_number=part_num,
                        hours_allocated=seg_hours,
                        start_date=seg_start,
                        end_date=seg_end,
                        out_of_quarter=(seg_end > q_end),
                        daily_hours_json=json.dumps(seg_daily) if seg_daily else None,
                    )
                    new_assignments.append(a)

                if effective_end is not None:
                    phase_end = effective_end

        for a in new_assignments:
            if a not in pinned_existing:
                self.db.add(a)

        # Получить ID новых назначений и восстановить рёбра предшественников
        # по логическим ключам, затем посеять дефолтную цепочку для первого
        # compute (когда снапшот пуст). Сдвиг по графу выполняем после.
        self.db.flush()
        self._restore_predecessors(new_assignments, pred_snapshot)
        # Восстановить флаг «пользователь явно правил связи» на хотя бы одной
        # фазе каждой такой инициативы — чтобы default-seeder её пропустил.
        if user_touched_items_snapshot:
            for a in new_assignments:
                if a.backlog_item_id in user_touched_items_snapshot:
                    a.predecessors_user_set = True
        # Восстановить pinned_employee на той же фазе инициативы:
        # employee-only пин не препятствует пересчёту дат, но должен сохраниться
        # при следующих compute, чтобы исполнитель не «отъехал» обратно к
        # автовыбору allocator-а.
        if pinned_employee_phase_snapshot:
            for a in new_assignments:
                if (a.backlog_item_id, a.phase) in pinned_employee_phase_snapshot:
                    a.pinned_employee = True
        self.db.flush()
        self._ensure_default_predecessors(plan_id, new_assignments)
        self.db.flush()
        preds = self._load_predecessors(plan_id)
        self._shift_to_obey_predecessors(
            new_assignments,
            preds,
            q_start,
            q_end_extended,
            alloc_by_item,
            remaining=remaining,
            preempt_locked=preempt_locked,
            original_avail=original_avail,
            unlaid=unlaid,
        )

        # Pinned_split — только структурный маркер N частей. После shift его
        # start_date может попасть на выходной/отпуск; перераскладываем часы
        # через allocator. earliest_start считаем тем же образом, что в основном
        # цикле: по концам предшественников (_earliest_after), либо q_start для
        # user_touched инициатив без входящих рёбер. pinned_start (явная
        # заморозка даты) — обходим.
        by_id_for_split = {x.id: x for x in new_assignments if x.id}
        # Идём в топологическом порядке, чтобы part2 видела обновлённый
        # end_date part1, а qa в том же item — обновлённый end последней
        # части dev.
        split_order = self._topological_order(new_assignments, preds)
        for a in split_order:
            if not a.pinned_split or a.pinned_start:
                continue
            if not a.employee_id or not a.hours_allocated:
                continue
            if a.employee_id not in remaining:
                continue
            pred_ids = preds.get(a.id, [])
            pred_starts = [
                _earliest_after(by_id_for_split[pid], a)
                for pid in pred_ids
                if pid in by_id_for_split and by_id_for_split[pid].end_date
            ]
            if pred_starts:
                earliest = max(max(pred_starts), q_start)
            elif (
                a.backlog_item_id in user_touched_items_snapshot
                and (a.backlog_item_id, a.phase) not in phases_with_inbound_pred
            ):
                # Зеркалим main-loop (lines ~581-585): пользователь снял
                # предшественников у этой фазы → ищем ресурс с q_start, не
                # от старого a.start_date.
                earliest = q_start
            elif a.backlog_item_id in user_touched_items_snapshot:
                earliest = q_start
            elif a.start_date:
                earliest = a.start_date
            else:
                earliest = q_start
            # Дневная ёмкость фазы для сотрудника — involvement × parallel.
            # Без этой шапки аллокатор берёт календарный 8ч/день и кладёт всю
            # норму в день, игнорируя involvement (например 0.7 → 5.6 cap),
            # что выглядит на breakdown как «доступно 5.6 / назначено 8.0».
            split_item = (
                self.db.get(BacklogItem, a.backlog_item_id)
                if a.backlog_item_id
                else None
            )
            split_inv = (
                self._involvement_for_phase(split_item, a.phase, a.employee_id)
                if split_item
                else None
            )
            split_parallel = (
                _resolve_parallel_count_legacy(split_item, a.phase)
                if split_item
                else 1
            )
            split_cap = self._daily_role_capacity(
                avail_hours=8.0,
                involvement=split_inv,
                parallel_count=split_parallel,
            )
            # Вернуть в пул дни, которые ЭТА строка заняла на предыдущем шаге
            # (_shift_to_obey_predecessors уже раскладывает pinned_split строки
            # с предшественником и списывает их дни). Без refund повторная
            # раскладка увидит эти дни занятыми СОБОЙ ЖЕ и сдвинет фазу вперёд
            # на ложно «занятые» дни. Возвращаем ровно столько, сколько строка
            # списала (из её daily_hours_json), capped на исходную ёмкость дня —
            # чтобы не затереть consumption других фаз/инициатив на тех же днях.
            emp_days_sp = remaining[a.employee_id]
            orig_days_sp = (original_avail or {}).get(a.employee_id, {})
            try:
                old_daily_sp = json.loads(a.daily_hours_json) if a.daily_hours_json else {}
            except json.JSONDecodeError:
                old_daily_sp = {}
            for k, h_used in old_daily_sp.items():
                try:
                    d_old = date.fromisoformat(k)
                except ValueError:
                    continue
                if d_old not in orig_days_sp:
                    continue
                emp_days_sp[d_old] = min(
                    orig_days_sp[d_old], emp_days_sp.get(d_old, 0.0) + float(h_used)
                )
            segments, daily = self._allocate_hours_with_breakdown(
                a.employee_id,
                float(a.hours_allocated),
                earliest,
                q_end_extended,
                remaining,
                daily_capacity=split_cap,
                preempt_locked=preempt_locked,
                original_capacity=original_avail,
            )
            if not segments:
                continue
            new_start = segments[0][0]
            new_end = segments[-1][1]
            a.start_date = new_start
            a.end_date = new_end
            a.out_of_quarter = new_end > q_end
            a.daily_hours_json = (
                json.dumps({d.isoformat(): h for d, h in daily.items()})
                if daily
                else None
            )
            # Если есть последующие части той же фазы (предшественник=эта),
            # они процессятся ниже в том же цикле; их earliest подтянется к
            # обновлённому end_date через pred_ends. by_id_for_split уже
            # ссылается на эти объекты — изменения видны.

        # CPM на первичных датах
        self._compute_cpm(new_assignments, q_end_extended)

        # RCPSP-выравнивание перегрузок
        leveler = RcpspLeveler()
        # Переназначать можно только внутри своей команды. Перегрузку
        # выравниватель меряет по ёмкости без чужих броней: пересечение с
        # другой командой — отдельный «живой» конфликт в плане привлекающей
        # команды (см. get_gantt), а не перегрузка в домашнем. А вот двигать
        # фазы (сдвиг, переназначение) — только на часы, свободные от броней
        # других команд, как и при раскладке.
        role_pools = self._build_role_pools(team_employees)
        # Разработчика из колонки «Разработчик» сценария не подменяем: нехватка
        # времени у него — конфликт. Флаг закрепления не ставим — у него другой
        # смысл (переживает пересчёт, отметка «закреплено вручную» на диаграмме).
        locked_devs = {
            (iid, "dev"): r.people.developer_employee_id
            for iid, r in context.items()
            if r.people.developer_employee_id
            and assignments_by_role["dev"].get(iid) == r.people.developer_employee_id
        }
        leveling_events = leveler.level(
            new_assignments, raw_avail, q_end_extended, role_pools,
            placement_availability=avail,
            locked=locked_devs,
        )
        # Always recompute CPM — leveling may have shifted dates; cheap O(N) anyway
        self._compute_cpm(new_assignments, q_end_extended)
        # Cache events for Stage B persist_conflicts
        self._last_leveling_events = leveling_events

        # Post-leveler QA sync: leveler сдвигает employee-фазы (например dev_3)
        # вперёд под перегрузки, а QA-фазы (employee_id=None) не выравниваются,
        # их даты выставил предыдущий _shift_to_obey_predecessors на основе
        # PRE-leveler концов dev. Если leveler сдвинул предшественника QA,
        # QA-кусок остаётся в старом окне и накладывается на свой dev.
        # Лечим: для каждой QA-строки с preds пересобираем layout под текущие
        # pred.end_date через тот же calendar-based fill, что и в основной
        # ветке _shift_to_obey_predecessors.
        by_id_post = {x.id: x for x in new_assignments if x.id}
        qa_cal_anomalies_post: Dict[date, float] = {
            row.date: row.hours for row in qa_cal_rows
        }
        def _qa_cal_post(d: date) -> float:
            h = qa_cal_anomalies_post.get(d)
            if h is None:
                return DEFAULT_HOURS_PER_DAY if d.weekday() < 5 else 0.0
            return h

        for a in new_assignments:
            if a.phase != "qa" or a.pinned_start:
                continue
            if not a.hours_allocated or a.hours_allocated <= 0:
                continue
            pred_ids = preds.get(a.id, [])
            if not pred_ids:
                continue
            pred_ends = [
                by_id_post[pid].end_date
                for pid in pred_ids
                if pid in by_id_post and by_id_post[pid].end_date
            ]
            if not pred_ends:
                continue
            new_start = max(pred_ends) + timedelta(days=1)
            if a.start_date == new_start:
                # Дрифт daily также возможен; проверка как в _shift_to_obey_predecessors.
                try:
                    cur = json.loads(a.daily_hours_json) if a.daily_hours_json else {}
                    cur_sum = sum(float(v) for v in cur.values())
                except (json.JSONDecodeError, ValueError):
                    cur_sum = -1.0
                if abs(cur_sum - float(a.hours_allocated)) <= 0.01:
                    continue
            item_obj = self.db.get(BacklogItem, a.backlog_item_id)
            qa_inv = (
                self._involvement_for_phase(item_obj, "qa") or 1.0
                if item_obj else 1.0
            )
            qa_hours_part = float(a.hours_allocated or 0.0)
            qa_daily: Dict[date, float] = {}
            remaining_h = qa_hours_part
            cursor = new_start
            while remaining_h > 0.001 and cursor <= q_end_extended:
                avail_h_post = _qa_cal_post(cursor) * qa_inv
                if avail_h_post > 0:
                    take = min(remaining_h, avail_h_post)
                    qa_daily[cursor] = take
                    remaining_h -= take
                cursor += timedelta(days=1)
            if qa_daily:
                a.start_date = min(qa_daily.keys())
                a.end_date = max(qa_daily.keys())
                a.daily_hours_json = json.dumps(
                    {d.isoformat(): h for d, h in qa_daily.items()}
                )
                a.out_of_quarter = a.end_date > q_end

        # Post-QA-sync propagation: OPO (и другие non-pinned employee-фазы)
        # были созданы в main-loop с earliest_start = pre-shift конца QA.
        # После QA-sync концы QA могли сдвинуться (leveler + cascade-split),
        # но OPO остался на старом start. Повторный вызов _shift пропагирует
        # обновлённые preds через граф: pinned_start пропускаются (line 1796),
        # уже-корректные строки скипают (line 1813), сдвигаются только реально
        # отставшие. Refund-then-reallocate в non-QA ветке корректно сохраняет
        # `remaining` (вернёт ровно то, что списала, и заново снимет).
        self._shift_to_obey_predecessors(
            new_assignments,
            preds,
            q_start,
            q_end_extended,
            alloc_by_item,
            remaining=remaining,
            preempt_locked=preempt_locked,
            original_avail=original_avail,
            unlaid=unlaid,
        )

        # Защитный clamp дат к рабочим дням: start_date/end_date не должны
        # попадать на выходные, праздники или дни с нулевой доступностью
        # (отпуска). Иначе бар визуально «вылазит» на выходные, что выглядит
        # неаккуратно. Источник правды — daily_hours_json (если есть) или
        # availability сотрудника.
        for a in new_assignments:
            if not a.start_date or not a.end_date:
                continue
            # 1. Предпочитаем границы из daily_hours_json (там только дни с часами).
            if a.daily_hours_json:
                try:
                    daily_keys = [
                        date.fromisoformat(k)
                        for k, v in json.loads(a.daily_hours_json).items()
                        if float(v) > 0.0
                    ]
                except (json.JSONDecodeError, ValueError):
                    daily_keys = []
                if daily_keys:
                    a.start_date = min(daily_keys)
                    a.end_date = max(daily_keys)
                    continue
            # 2. Fallback: подтянуть start вперёд / end назад к первому/
            #    последнему дню с avail > 0 для сотрудника.
            emp_avail = avail.get(a.employee_id, {}) if a.employee_id else {}
            if not emp_avail:
                continue
            s = a.start_date
            while s <= a.end_date and emp_avail.get(s, 0.0) <= 0.01:
                s += timedelta(days=1)
            e = a.end_date
            while e >= a.start_date and emp_avail.get(e, 0.0) <= 0.01:
                e -= timedelta(days=1)
            if s <= e:
                a.start_date = s
                a.end_date = e

        # Persist conflicts (Stage B): сначала агрегатор склеивает daily
        # OVERLOAD-события в диапазоны и проштамповывает шаблонные сообщения.
        from app.services.conflict_aggregator import aggregate_conflicts

        detected = self._build_conflict_dicts(
            plan, new_assignments, employees, q_end, borrowed=borrowed
        )
        # ОПЭ с одной закреплённой частью сверяется, как обычная фаза: вторую
        # часть раскладывал основной проход.
        opo_partial = {(item_id, "opo") for item_id in opo_half_pinned}
        detected += self._unplaced_conflict_dicts(
            items, new_assignments, alloc_by_item, pinned_phase_keys - opo_partial,
            assignments_by_role, unstaffed, {d["type"] for d in detected},
            unlaid,
            pinned_start={
                (x.backlog_item_id, x.phase) for x in pinned_start_rows
            } - opo_partial,
        )
        detected = aggregate_conflicts(detected, db_session=self.db)
        self._persist_conflicts(plan_id, detected)

        plan.status = "ready"
        plan.computed_at = datetime.utcnow()
        # Запомнить учтённые брони тех, кого покажет диаграмма: состав
        # команды и привлечённых, получивших в плане фазы. Привлечённый без
        # фаз (например, занятый «Разработчик» из Jira) в неё не попадает —
        # его брони в отпечатке дали бы пометку «устарел» сразу после расчёта.
        # Так же — заблокированные дни их основных команд.
        staffed = {a.employee_id for a in new_assignments}
        shown = team_ids | staffed
        plan.external_fingerprint = cto.fingerprint(
            (b for b in subtracted if b.employee_id in shown),
            sb.cells_by_team(
                {eid: days for eid, days in blocked.items() if eid in shown},
                exclude_team=plan.team,
            ),
        )
        self.db.commit()

    def _allocate_hours_with_breakdown(
        self,
        employee_id: str,
        total_hours: float,
        earliest_start: date,
        deadline: date,
        remaining: Dict[str, Dict[date, float]],
        daily_capacity: Optional[float] = None,
        preempt_locked: Optional[Dict[str, set]] = None,
        original_capacity: Optional[Dict[str, Dict[date, float]]] = None,
    ) -> Tuple[List[Tuple[date, date, float, int]], Dict[date, float]]:
        """Распределить total_hours по рабочим дням начиная с earliest_start.

        Возвращает (segments, daily_used) где:
        - segments — список (start, end, hours, part_number).  Когда
          preempt_locked прерывает текущий сегмент, закрывается и открывается
          новый с part_number+1.
        - daily_used — {date: hours} использованные часы по каждому дню.

        Если задан ``daily_capacity`` — за один день фаза не возьмёт больше
        этой величины.
        """
        _ = original_capacity  # unused; kept for future
        locked: set = (preempt_locked or {}).get(employee_id, set())
        emp_days = remaining.get(employee_id, {})
        remaining_h = total_hours
        daily_used: Dict[date, float] = {}

        segments: List[Tuple[date, date, float, int]] = []
        seg_start: Optional[date] = None
        seg_end: Optional[date] = None
        seg_hours = 0.0
        part_num = 1

        d = earliest_start
        while remaining_h > 0.01 and d <= deadline:
            # Preempting-locked day: close current segment, skip this day
            if d in locked:
                if seg_start is not None and seg_end is not None and seg_hours > 0:
                    segments.append((seg_start, seg_end, seg_hours, part_num))
                    part_num += 1
                    seg_start = None
                    seg_end = None
                    seg_hours = 0.0
                d += timedelta(days=1)
                continue

            avail_h = emp_days.get(d, 0.0)
            cap = avail_h if daily_capacity is None else min(avail_h, daily_capacity)
            if cap > 0:
                if seg_start is None:
                    seg_start = d
                # Сотые: дроби вроде 8 × 0,7 = 5,6 копят погрешность, и фаза
                # в 80 ч сохранялась как 79,99999999999997.
                used = round(min(cap, remaining_h), 2)
                # День занят этой фазой целиком — другие фазы того же сотрудника
                # не могут садиться на этот день параллельно (relay/serialization).
                # Исключение: ПОСЛЕДНИЙ день фазы. Если фаза взяла только часть
                # дневной ёмкости (например 0.8 ч из 7.2), остаток оставляем
                # доступным для следующей по приоритету инициативы — spillover
                # на тот же день. Приоритет сохраняется: items обрабатываются
                # в порядке очереди сценария, поэтому младшие задачи увидят
                # leftover только после того, как старшие закончили распределение.
                emp_days[d] = 0.0
                remaining_h = round(remaining_h - used, 2)
                seg_hours = round(seg_hours + used, 2)
                daily_used[d] = used
                seg_end = d
                if remaining_h <= 0.01:
                    leftover = avail_h - used
                    # Остаток последнего дня доступен следующей по приоритету
                    # фазе того же сотрудника. Ограничиваем его потолком по
                    # вовлечённости (daily_capacity = норма × involvement), а
                    # не полной нормой дня — иначе две фазы разных задач за
                    # день суммарно превышают involvement-ёмкость (5 + 3 = 8
                    # при потолке 5.6). Связывающим оказывается потолок этой
                    # фазы; фаза с меньшей вовлечённостью дополнительно урежет
                    # себя сама (min с собственным daily_capacity) — так
                    # эффективно действует минимальная вовлечённость дня.
                    if daily_capacity is not None:
                        leftover = min(leftover, daily_capacity - used)
                    emp_days[d] = max(0.0, leftover)
            d += timedelta(days=1)

        if seg_start is not None and seg_end is not None and seg_hours > 0:
            segments.append((seg_start, seg_end, seg_hours, part_num))

        return segments, daily_used

    def _allocate_hours(
        self,
        employee_id: str,
        total_hours: float,
        earliest_start: date,
        deadline: date,
        remaining: Dict[str, Dict[date, float]],
        daily_capacity: Optional[float] = None,
        preempt_locked: Optional[Dict[str, set]] = None,
        original_capacity: Optional[Dict[str, Dict[date, float]]] = None,
    ) -> List[Tuple[date, date, float, int]]:
        """Обёртка над _allocate_hours_with_breakdown (backward compat)."""
        segs, _ = self._allocate_hours_with_breakdown(
            employee_id, total_hours, earliest_start, deadline, remaining,
            daily_capacity=daily_capacity,
            preempt_locked=preempt_locked,
            original_capacity=original_capacity,
        )
        return segs

    def _retain_project_pins(
        self, plan: ResourcePlan, items: List[BacklogItem], allocations: Dict[str, ScenarioAllocation],
    ) -> None:
        """Перенести раскладку этапа до очистки выбывших строк. Идентификаторы и связи сохраняются."""
        projects = {it.issue_id: it for it in items if it.issue and _initiative(it.issue)}
        if not projects or not plan.team:
            return
        rows = self.db.scalars(
            select(ResourcePlanAssignment)
            .options(joinedload(ResourcePlanAssignment.backlog_item).joinedload(BacklogItem.issue))
            .where(ResourcePlanAssignment.plan_id == plan.id)
        ).all()
        groups = defaultdict(list)
        for row in rows:
            issue = row.backlog_item.issue
            if not issue:
                continue
            if issue.id in projects:
                groups[issue.id].append(row)
            elif (issue.issue_type in EPICS and issue.team == plan.team
                  and issue.parent_id in projects and row.backlog_item_id not in allocations):
                groups[issue.parent_id].append(row)

        for pid, group in groups.items():
            project = projects[pid]
            old = [a for a in group if a.backlog_item_id != project.id]
            if len({a.backlog_item_id for a in group}) > 1:
                if any(a.is_pinned or a.predecessors_user_set for a in old):
                    raise ProjectPinConflict(
                        f"{project.issue.key}. В плане несколько этапов с ручными правками. "
                        "Сверьте закрепления и связи, снимите их у этапов и повторите расчёт."
                    )
                group = [a for a in group if a.backlog_item_id == project.id]
            for phase in {a.phase for a in group if a.pinned_start or a.pinned_split}:
                parts = [a for a in group if a.phase == phase]
                expected = self._phase_hours(project, phase, allocations)
                total = sum(a.hours_allocated or 0 for a in parts)
                if abs(expected - total) <= 0.01:
                    continue
                if len(parts) == 1 and not parts[0].pinned_split and expected > 0 and phase != "opo":
                    parts[0].hours_allocated = expected
                    continue
                raise ProjectPinConflict(
                    f"{project.issue.key}. {PHASE_LABEL.get(phase, phase)} — закреплено {total:g} ч, "
                    f"в сценарии {expected:g} ч. Сверьте оценку или снимите закрепление "
                    "и разбивку фазы перед пересчётом."
                )
            for row in group:
                if row.backlog_item_id != project.id:
                    row.backlog_item = project
        self.db.flush()

    def _load_items(self, plan: ResourcePlan) -> List[BacklogItem]:
        """Загрузить включённые инициативы сценария."""
        if plan.scenario_id:
            rows = (
                self.db.execute(
                    select(BacklogItem)
                    .options(joinedload(BacklogItem.issue), joinedload(BacklogItem.assignee),
                             joinedload(BacklogItem.developer))
                    .join(
                        ScenarioAllocation,
                        ScenarioAllocation.backlog_item_id == BacklogItem.id,
                    )
                    .where(
                        ScenarioAllocation.scenario_id == plan.scenario_id,
                        ScenarioAllocation.included_flag == True,  # noqa: E712
                    )
                )
                .scalars()
                .all()
            )
            return list(rows)
        return []

    def _load_alloc_by_item(self, plan: ResourcePlan) -> Dict[str, ScenarioAllocation]:
        """{backlog_item_id: ScenarioAllocation} для included allocations плана.

        Нужно чтобы консьюмеры пер-роль часов читали override через
        effective_estimate_hours, а не сырые BacklogItem.estimate_*.
        """
        if not plan.scenario_id:
            return {}
        scenario = self.db.get(PlanningScenario, plan.scenario_id)
        query = select(ScenarioAllocation).where(
            ScenarioAllocation.scenario_id == plan.scenario_id,
            ScenarioAllocation.included_flag.is_(True),
        )
        if scenario and scenario.status == "draft":
            from app.services.team_estimates import draft_rows, scenario_estimates

            query = query.options(joinedload(ScenarioAllocation.backlog_item).joinedload(BacklogItem.issue))
            rows = draft_rows(self.db, scenario, self.db.scalars(query), scenario_estimates(self.db, scenario))
        else:
            rows = self.db.scalars(query).all()
        return {a.backlog_item_id: a for a in rows}

    def _phase_hours(
        self,
        item: BacklogItem,
        phase: str,
        alloc_by_item: Dict[str, ScenarioAllocation],
    ) -> float:
        """Часы фазы: через effective если есть allocation, иначе из BacklogItem."""
        alloc = alloc_by_item.get(item.id)
        if alloc is not None:
            hours = dict(effective_estimate_hours(alloc))
        else:
            hours = {
                p: float(getattr(item, f, 0) or 0.0)
                for p, f in PHASE_HOURS_FIELD.items()
            }
        if self._opo_off:
            hours = opo_policy.fold(hours, item.opo_analyst_ratio)
        return float(hours.get(phase, 0.0) or 0.0)

    def _load_plan_context(self, plan: ResourcePlan) -> None:
        """Настройки квартала плана: отсечка ОПЭ и справочник вовлечённости."""
        self._opo_off = opo_policy.is_off(self.db, plan.year, plan.quarter)
        try:
            quarter = int(str(plan.quarter or "").upper().lstrip("Q"))
        except ValueError:
            quarter = 0
        self._involvement_defaults = team_defaults(
            self.db, plan.team, plan.year, quarter or None,
        )
        # Личная вовлечённость — после загрузки людей плана (compute_schedule).
        self._personal_involvement = {}

    def _load_employees(self, plan: ResourcePlan) -> List[Employee]:
        """Загрузить активных сотрудников, состоявших в команде в окне плана.

        Состав берётся по пересечению периода участия с кварталом: выбывший
        в середине квартала остаётся в пуле (его дни до ухода реальны), а
        выбывший до начала квартала — нет.
        """
        q_start, q_end = self._quarter_bounds(plan)
        emp_ids = tm.members_overlapping(self.db, [plan.team], q_start, q_end)
        if not emp_ids:
            return []
        rows = (
            self.db.execute(
                select(Employee).where(
                    Employee.id.in_(list(emp_ids)),
                    Employee.is_active == True,  # noqa: E712
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    def _load_borrowed(self, ids: set) -> List[Employee]:
        """Активные сотрудники вне команды плана, попавшие в план.

        Источники — ручное закрепление фазы, «Разработчик» из Jira,
        исполнитель, выбранный в сценарии вручную, и разработчик из колонки
        сценария.
        """
        ids = {i for i in ids if i}
        if not ids:
            return []
        rows = (
            self.db.execute(
                select(Employee).where(
                    Employee.id.in_(list(ids)),
                    Employee.is_active == True,  # noqa: E712
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    def _subtracted_bookings(
        self,
        plan: ResourcePlan,
        employees: List[Employee],
        borrowed: set,
        start: date,
        end: date,
    ) -> List[cto.ExternalBooking]:
        """Брони людей плана в опорных планах других команд, которые вычитаются
        из их доступности: сначала домашняя команда (см. `cto.subtractable`)."""
        return cto.subtractable(
            cto.external_bookings(
                self.db,
                team=plan.team,
                year=plan.year,
                quarter=cto.quarter_num(plan.quarter),
                employee_ids=[e.id for e in employees],
                start=start,
                end=end,
            ),
            borrowed,
        )

    def _team_fingerprint(self, plan: ResourcePlan) -> str:
        """Отпечаток вычитаемых броней состава команды и заблокированных дней
        их основных команд — для плана без задач.

        Диаграмма такого плана сверяет брони состава так же, как у любого
        другого, — без отпечатка пометку «устарел» не снимал бы и пересчёт.
        """
        try:
            q_start, _, q_end_extended = self._quarter_bounds_extended(plan)
        except ValueError:
            # Квартал не разобрать — диаграмма такой план не показывает.
            return cto.fingerprint([])
        employees = self._load_employees(plan)
        blocked = sb.resolve_blocked_days(
            self.db, employees, q_start, q_end_extended, plan.team
        )
        return cto.fingerprint(
            self._subtracted_bookings(
                plan, employees, set(), q_start, q_end_extended
            ),
            sb.cells_by_team(blocked, exclude_team=plan.team),
        )

    def _quarter_bounds(self, plan: ResourcePlan) -> Tuple[date, date]:
        """Вернуть (начало, конец) квартала плана. ValueError на мусоре."""
        from app.services.capacity_service import QUARTER_MONTHS

        raw = str(plan.quarter or "").strip().upper().replace("Q", "")
        try:
            quarter_num = int(raw)
        except ValueError as e:
            raise ValueError(
                f"plan.quarter='{plan.quarter}' не парсится как номер квартала"
            ) from e
        if quarter_num not in QUARTER_MONTHS:
            raise ValueError(
                f"plan.quarter={quarter_num} вне диапазона 1..4"
            )
        months = QUARTER_MONTHS[quarter_num]
        year = plan.year or date.today().year
        q_start = date(year, months[0], 1)
        last_month = months[-1]
        last_day = cal_module.monthrange(year, last_month)[1]
        q_end = date(year, last_month, last_day)
        return q_start, q_end

    def _quarter_bounds_extended(
        self, plan: ResourcePlan
    ) -> Tuple[date, date, date]:
        """Вернуть (q_start, q_end, q_end_extended).

        ``q_end_extended = q_end + 1 месяц`` — буфер spillover, в который
        разрешено выползать pinned-фазам и аллокатору. Строгий ``q_end``
        по-прежнему используется как граница флага ``out_of_quarter``.
        """
        q_start, q_end = self._quarter_bounds(plan)
        q_end_extended = q_end + relativedelta(months=1)
        return q_start, q_end, q_end_extended

    def _assign_employees(
        self,
        items: List[BacklogItem],
        employees: List[Employee],
        pinned: Optional[Dict[Tuple[str, str, int], str]] = None,
        alloc_by_item: Optional[Dict[str, ScenarioAllocation]] = None,
        emp_group: Optional[Dict[str, Set[str]]] = None,
        item_group: Optional[Dict[str, WorkGroup]] = None,
        capacity: Optional[Dict[str, float]] = None,
        jira_dev: Optional[Dict[str, str]] = None,
        borrowed: Optional[set] = None,
        context: Optional[Dict[str, ResourceItem]] = None,
    ) -> Dict[str, Dict[str, Optional[str]]]:
        """{phase: {item_id: employee_id|None}} с учётом ролей и закреплений.

        Исполнитель фазы, по убыванию приоритета: закреп вручную (``pinned``:
        {(item_id, phase, part_number): employee_id}) → разработчик из колонки
        сценария (для разработки; без проверки ёмкости; исполнитель строки
        тогда идёт на анализ, а совпавший с разработчиком — никуда) →
        исполнитель строки сценария на фазе своей роли (см.
        `_scenario_executor`; подтянутый из Jira встаёт на разработку, только
        если хватает ёмкости) → для разработки «Разработчик» из Jira
        (``jira_dev``, из любой команды), если его ёмкости квартала
        (``capacity`` — уже за вычетом броней других команд) хватает на часы
        разработки → жадный подбор внутри команды: анализ — из пула
        ANALYST_ROLES без разработчика строки, разработка — из DEV_ROLES
        (fallback — вся команда). В команде с группами сначала перебираются
        свои по группе; сосед из другой группы берётся, только когда своих уже
        не хватает по ёмкости квартала (см. `_pick_in_group`). Закреп,
        разработчика из колонки и исполнителя сценария нехватка времени не
        отменяет: неразмещённые часы дают конфликт.
        - qa:  всегда None (часы-only, дату назначаем без сотрудника).
        - opo: не возвращается — реально создаётся как 2 строки через
               `_opo_split` в compute_schedule.

        ``borrowed`` — привлечённые из других команд: в жадные пулы не
        попадают; в план — закрепом, как «Разработчик» из Jira, как
        исполнитель, выбранный в сценарии вручную, или как разработчик из
        колонки сценария.
        """
        pinned = pinned or {}
        alloc_by_item = alloc_by_item or {}
        emp_group = emp_group or {}
        item_group = item_group or {}
        capacity = capacity or {}
        jira_dev = jira_dev or {}
        borrowed = borrowed or set()
        # Жадный подбор и подстановка по имени — только из своей команды.
        team_emps = [e for e in employees if e.id not in borrowed]
        all_by_id: Dict[str, Employee] = {e.id: e for e in employees}
        by_id: Dict[str, Employee] = {e.id: e for e in team_emps}
        # Резолв по display_name для fallback (если bk.assignee_employee_id NULL,
        # но в связанной Issue есть assignee_display_name — пробуем найти сотрудника).
        by_name: Dict[str, str] = {}
        for e in team_emps:
            if e.display_name:
                # При коллизии имён берём первого; production-correct fix —
                # заполнять BacklogItem.assignee_employee_id при refresh-from-jira.
                by_name.setdefault(e.display_name.strip().lower(), e.id)

        dev_ids = [e.id for e in team_emps if (e.role or "").lower() in DEV_ROLES]
        if not dev_ids:
            dev_ids = [e.id for e in team_emps]

        analyst_ids = [e.id for e in team_emps if (e.role or "").lower() in ANALYST_ROLES]

        load: Dict[str, float] = defaultdict(float)
        result: Dict[str, Dict[str, Optional[str]]] = {p: {} for p in PHASE_ORDER}

        for item in items:
            an_hours = self._phase_hours(item, "analyst", alloc_by_item)
            dev_hours = self._phase_hours(item, "dev", alloc_by_item)
            people = context[item.id].people if context else item
            executor_id, executor_phase = self._scenario_executor(
                people, all_by_id, by_id, by_name, an_hours
            )
            # Разработчик из колонки сценария (выбран вручную). Тогда
            # исполнитель строки идёт на анализ, какая бы ни была роль; один
            # человек не ведёт обе фазы — совпал с разработчиком, анализ
            # подбирается из пула.
            dev_col = people.developer_employee_id
            if dev_col not in all_by_id:
                dev_col = None
            if dev_col:
                if executor_id == dev_col:
                    executor_id, executor_phase = None, None
                elif executor_id:
                    executor_phase = "analyst"

            # ── analyst ────────────────────────────────────────────────
            analyst_id: Optional[str] = pinned.get((item.id, "analyst", 1))
            if not analyst_id and executor_phase == "analyst":
                analyst_id = executor_id
            # Исполнителя анализа нет — наименее загруженный из пула
            # аналитиков команды, чтобы фаза «Анализ» всё равно появилась.
            # Разработчика строки в пул не берём.
            if not analyst_id and analyst_ids:
                analyst_id = self._pick_in_group(
                    [x for x in analyst_ids if x != dev_col],
                    item_group.get(item.id), load, an_hours,
                    emp_group, capacity,
                )
            if analyst_id:
                load[analyst_id] += an_hours
            result["analyst"][item.id] = analyst_id

            # ── dev ────────────────────────────────────────────────────
            dev_id: Optional[str] = pinned.get((item.id, "dev", 1))
            # Разработчик из колонки ставится без проверки ёмкости:
            # нехватка времени — конфликт, как у ручного исполнителя.
            if not dev_id and dev_col:
                dev_id = dev_col
            # Исполнитель, подтянутый из Jira, как и «Разработчик» из Jira,
            # берёт разработку, только если ему хватает ёмкости квартала;
            # выбранный вручную — без замены (нехватка даёт конфликт).
            if (
                not dev_id
                and executor_id
                and executor_phase == "dev"
                and (
                    people.assignee_manual
                    or load[executor_id] + dev_hours
                    <= capacity.get(executor_id, float("inf"))
                )
            ):
                dev_id = executor_id
            jira_id = jira_dev.get(item.id)
            # Занятый «Разработчик» из Jira не получает работу, которую некуда
            # положить: без этой проверки фаза без единого свободного дня
            # пропадала из плана молча.
            if (
                not dev_id
                and jira_id
                and load[jira_id] + dev_hours <= capacity.get(jira_id, float("inf"))
            ):
                dev_id = jira_id
            if not dev_id and dev_ids:
                dev_id = self._pick_in_group(
                    dev_ids, item_group.get(item.id), load, dev_hours,
                    emp_group, capacity,
                )
            if dev_id:
                load[dev_id] += dev_hours
            result["dev"][item.id] = dev_id

            # ── qa: без сотрудника ─────────────────────────────────────
            result["qa"][item.id] = None

            # OPO здесь не пишем — реальные 2 строки (analyst+dev) создаются
            # через _opo_split в compute_schedule.

        return result

    def _scenario_executor(
        self,
        item: BacklogItem | People,
        all_by_id: Dict[str, Employee],
        team_by_id: Dict[str, Employee],
        by_name: Dict[str, str],
        an_hours: float,
    ) -> Tuple[Optional[str], Optional[str]]:
        """(исполнитель строки сценария, фаза, на которую он встаёт) или (None, None).

        Выбранный в сценарии вручную — из любой команды (станет привлечённым).
        Подтянутый из Jira — только свой: исполнитель инициативы из чужой
        команды часто заказчик. Своего исполнителя нет — ищем своего по имени
        исполнителя задачи в Jira. Фаза — по роли: разработчик → разработка;
        аналитик, РП, консультант → анализ; роли нет или иная → анализ, а
        если у задачи нет часов анализа — разработка.
        """
        eid = item.assignee_employee_id
        if item.assignee_manual:
            emp = all_by_id.get(eid) if eid else None
        else:
            emp = team_by_id.get(eid) if eid else None
            source = item.issue if isinstance(item, BacklogItem) else item
            if emp is None and source is not None and source.assignee_display_name:
                name_id = by_name.get(source.assignee_display_name.strip().lower())
                emp = team_by_id.get(name_id) if name_id else None
        if emp is None:
            return None, None
        role = (emp.role or "").lower()
        if role in DEV_ROLES:
            return emp.id, "dev"
        if role in ANALYST_ROLES or an_hours > 0:
            return emp.id, "analyst"
        return emp.id, "dev"

    def _pick_in_group(
        self,
        pool: List[str],
        group: Optional[WorkGroup],
        load: Dict[str, float],
        hours: float,
        emp_group: Dict[str, Set[str]],
        capacity: Dict[str, float],
    ) -> Optional[str]:
        """Кандидат из пула: свои по группе вперёд, соседи — если свои не влезают.

        Команда без деления (пустые карты групп) ведёт себя как раньше —
        greedy по минимальной нагрузке. «Свой» для группы — любой, у кого в
        квартале плана есть в ней доля (общий сотрудник свой сразу для
        нескольких групп, переведённый внутри квартала — для старой и новой).

        Своего берём, пока квартальная ёмкость самого свободного из группы
        вмещает часы фазы. Как только не вмещает — зовём самого свободного
        соседа из другой группы, у которого ёмкость ещё осталась. Инициативы
        идут по приоритету, поэтому своих разбирают сначала старшие задачи.
        """
        if not pool:
            return None
        best = min(pool, key=lambda eid: load[eid])
        if not group or not emp_group:
            return best
        participants = set(work_group_ids(group))
        own = [eid for eid in pool if not participants.isdisjoint(emp_group.get(eid, ()))]
        if not own:
            return best
        best_own = min(own, key=lambda eid: load[eid])
        if load[best_own] + hours <= capacity.get(best_own, float("inf")):
            return best_own
        outsiders = [
            eid
            for eid in pool
            if eid not in own and load[eid] + hours <= capacity.get(eid, float("inf"))
        ]
        if not outsiders:
            return best_own
        best_out = min(outsiders, key=lambda eid: load[eid])
        return best_out if load[best_out] < load[best_own] else best_own

    def _subgroup_context(
        self,
        plan: ResourcePlan,
        employees: List[Employee],
        items: List[BacklogItem],
        q_start: date,
        q_end: date,
        context: Optional[Dict[str, ResourceItem]] = None,
    ) -> Tuple[Dict[str, Set[str]], Dict[str, WorkGroup]]:
        """({сотрудник: его группы в квартале}, {item_id: группа}) для команды с делением.

        «Свои» для группы — все, у кого в квартале плана есть в ней доля: общий
        сотрудник свой для всех своих групп, переведённый внутри квартала — для
        обеих. Доля — ориентир, не лимит, поэтому ёмкость не режется по группам.
        Группа инициативы без своей — группа главного исполнителя на опорный
        день (сегодня, прижатый к кварталу); у поделённого — нет.
        """
        if not ss.team_subgroups(self.db, plan.team):
            return {}, {}
        team = plan.team or ""
        records = ss.load_team(self.db, team, [e.id for e in employees])
        # Группы считаем по дням реального членства в команде плана внутри
        # квартала. У кого членства в этом периоде нет (привлечён без записи
        # EmployeeTeam) — своих групп нет, обычный подбор greedy.
        emp_group: Dict[str, Set[str]] = {
            eid: set(weights)
            for eid, weights in ss.member_group_weights(
                self.db, team, records, q_start, q_end
            ).items()
        }
        if context is None:
            context = resource_items(self.db, plan, items)
        item_group: Dict[str, WorkGroup] = {}
        for it in items:
            gid = resource_group(context[it.id].people, records, q_start, q_end)
            if gid:
                item_group[it.id] = gid
        return emp_group, item_group

    def _opo_split(
        self,
        item: BacklogItem,
        analyst_id: Optional[str],
        dev_id: Optional[str],
        alloc_by_item: Optional[Dict[str, ScenarioAllocation]] = None,
    ) -> List[Tuple[Optional[str], float]]:
        """ОПЭ → 2 куска: [(analyst_id, an_hours), (dev_id, dev_hours)].

        Доля аналитика = ``item.opo_analyst_ratio`` (default 0.5).
        Часы округляются до 2 знаков; сумма равна total (последний кусок добирает остаток).
        """
        total = self._phase_hours(item, "opo", alloc_by_item or {})
        ratio = (
            item.opo_analyst_ratio if item.opo_analyst_ratio is not None else 0.5
        )
        an_hours = round(total * ratio, 2)
        dev_hours = round(total - an_hours, 2)
        return [(analyst_id, an_hours), (dev_id, dev_hours)]

    def _build_role_pools(self, employees: List[Employee]) -> Dict[str, List[str]]:
        """{employee_id: [peer_ids same role]} для reassign-стратегии."""
        by_role: Dict[str, List[str]] = defaultdict(list)
        for e in employees:
            if e.role:
                by_role[e.role.lower()].append(e.id)
        result: Dict[str, List[str]] = {}
        for e in employees:
            if e.role:
                result[e.id] = by_role[e.role.lower()]
        return result

    def _compute_cpm(
        self,
        assignments: List["ResourcePlanAssignment"],
        q_end: date,
    ) -> None:
        """Вычислить slack_days и is_on_critical_path для всех назначений.

        В последовательной цепи фаз (analyst→dev→qa→opo) каждая фаза
        инициативы имеет одинаковый total float = q_end - last_phase_end.
        Здесь `q_end` — обычно q_end_extended (q_end + 1 месяц), spillover в
        пределах extended-квартала — by design и не должен подсвечиваться как
        critical/LATE_START.
        """

        by_item: Dict[str, List["ResourcePlanAssignment"]] = defaultdict(list)
        for a in assignments:
            by_item[a.backlog_item_id].append(a)

        for item_assignments in by_item.values():
            opo = [a for a in item_assignments if a.phase == "opo" and a.end_date]
            all_dated = [a for a in item_assignments if a.end_date]
            if not all_dated:
                continue
            last_end = max(a.end_date for a in (opo if opo else all_dated))
            slack = (q_end - last_end).days
            for a in item_assignments:
                a.slack_days = float(slack)
                # Строгое неравенство: фаза, заканчивающаяся ровно на дедлайне,
                # не considered critical. Slack < 0 = инициатива переползла за
                # q_end_extended и реально требует внимания.
                a.is_on_critical_path = slack < 0

    # ------------------------------------------------------------------
    # Phase predecessor graph (свободный граф зависимостей)
    # ------------------------------------------------------------------

    def _snapshot_predecessors(
        self, plan_id: str
    ) -> List[Tuple[Tuple[str, str, int, Optional[str]], Tuple[str, str, int, Optional[str]]]]:
        """Снимок рёбер графа предшественников плана как пары логических ключей.

        Ключ: (backlog_item_id, phase, part_number, employee_id). После удаления
        и пересоздания назначений рёбра восстанавливаются по этим ключам.
        """
        from app.models import PhasePredecessor

        rows = (
            self.db.execute(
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
        if not rows:
            return []
        plan_assignments = (
            self.db.execute(
                select(ResourcePlanAssignment).where(
                    ResourcePlanAssignment.plan_id == plan_id
                )
            )
            .scalars()
            .all()
        )
        by_id = {a.id: a for a in plan_assignments}
        snap: List[Tuple[Tuple[str, str, int, Optional[str]], Tuple[str, str, int, Optional[str]]]] = []
        for r in rows:
            s = by_id.get(r.successor_assignment_id)
            p = by_id.get(r.predecessor_assignment_id)
            if not s or not p:
                continue
            snap.append(
                (
                    (s.backlog_item_id, s.phase, s.part_number, s.employee_id),
                    (p.backlog_item_id, p.phase, p.part_number, p.employee_id),
                )
            )
        return snap

    def _restore_predecessors(
        self,
        assignments: List[ResourcePlanAssignment],
        snapshot: List[
            Tuple[Tuple[str, str, int, Optional[str]], Tuple[str, str, int, Optional[str]]]
        ],
    ) -> None:
        """Воссоздать рёбра PhasePredecessor по снимку логических ключей.

        Lookup в две фазы:
        1. Точный 4-tuple (item, phase, part, employee_id) — для opo, где две
           строки на инициативу различаются только сотрудником.
        2. Fallback 3-tuple (item, phase, part) — для случаев, когда фаза
           reassigned на другого сотрудника (allocator выбрал другого peer).
           Берём единственного кандидата по 3-tuple; для phase=opo
           пропускаем 3-tuple fallback (дубликаты разруливать нечем).
        """
        if not snapshot:
            return
        from app.models import PhasePredecessor

        by_key_4: Dict[Tuple[str, str, int, Optional[str]], ResourcePlanAssignment] = {}
        by_key_3: Dict[Tuple[str, str, int], List[ResourcePlanAssignment]] = (
            defaultdict(list)
        )
        for a in assignments:
            by_key_4[(a.backlog_item_id, a.phase, a.part_number, a.employee_id)] = a
            by_key_3[(a.backlog_item_id, a.phase, a.part_number)].append(a)

        def resolve(
            key: Tuple[str, str, int, Optional[str]],
        ) -> Optional[ResourcePlanAssignment]:
            hit = by_key_4.get(key)
            if hit:
                return hit
            item_id, phase, part, _emp = key
            if phase == "opo":
                # Дубли OPO без точного employee_id-матча не resolved безопасно.
                return None
            candidates = by_key_3.get((item_id, phase, part), [])
            if len(candidates) == 1:
                return candidates[0]
            return None

        existing_pairs = self.db.execute(
            select(
                PhasePredecessor.successor_assignment_id,
                PhasePredecessor.predecessor_assignment_id,
            )
        ).all()
        seen: set[Tuple[str, str]] = {(r[0], r[1]) for r in existing_pairs}
        for succ_key, pred_key in snapshot:
            s = resolve(succ_key)
            p = resolve(pred_key)
            if not s or not p or not s.id or not p.id or s.id == p.id:
                continue
            pair = (s.id, p.id)
            if pair in seen:
                continue
            seen.add(pair)
            self.db.add(
                PhasePredecessor(
                    successor_assignment_id=s.id,
                    predecessor_assignment_id=p.id,
                )
            )

    def _ensure_default_predecessors(
        self,
        plan_id: str,
        assignments: List[ResourcePlanAssignment],
    ) -> None:
        """Дополнить недостающие рёбра дефолтной цепочки analyst→dev→qa→opo.

        Per-pair seeding: для каждой пары (prev, next) из PHASE_ORDER проверяем,
        что ребро в БД есть. Если нет — добавляем. Инициативы, где пользователь
        явно правил предшественников ХОТЯ БЫ ОДНОЙ ФАЗЫ (predecessors_user_set
        на этой фазе или флаг в snapshot), пропускаем целиком — пользователь
        мог удалить дефолтную связь намеренно.
        """
        from app.models import PhasePredecessor

        user_set_rows = (
            self.db.execute(
                select(ResourcePlanAssignment.backlog_item_id)
                .where(
                    ResourcePlanAssignment.plan_id == plan_id,
                    ResourcePlanAssignment.predecessors_user_set == True,  # noqa: E712
                )
                .distinct()
            ).all()
        )
        items_user_touched: set[str] = {r[0] for r in user_set_rows}

        existing_pairs: set[Tuple[str, str]] = {
            (r[0], r[1])
            for r in self.db.execute(
                select(
                    PhasePredecessor.successor_assignment_id,
                    PhasePredecessor.predecessor_assignment_id,
                )
            ).all()
        }

        by_item: Dict[str, Dict[str, List[ResourcePlanAssignment]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for a in assignments:
            by_item[a.backlog_item_id][a.phase].append(a)

        for item_id, phases in by_item.items():
            if item_id in items_user_touched:
                continue
            # Идём по парам в PHASE_ORDER. На каждой паре связываем «последняя
            # строка предыдущей фазы» → «все строки следующей фазы» (важно для
            # split-разбитой dev → qa и для двух строк opo).
            prev_phase_rows: Optional[List[ResourcePlanAssignment]] = None
            for ph in PHASE_ORDER:
                cur_rows = phases.get(ph)
                if not cur_rows:
                    continue
                if prev_phase_rows:
                    # «Последняя» строка предыдущей фазы — с максимальным part_number.
                    pred = max(prev_phase_rows, key=lambda x: x.part_number or 1)
                    prev_ids = {x.id for x in prev_phase_rows}
                    for succ in cur_rows:
                        if not succ.id or not pred.id:
                            continue
                        # Строка уже связана с предыдущей фазой — например,
                        # часть K разбитой фазы со своей частью K (параллельные
                        # ветки). Последнюю часть не навязываем: иначе первая
                        # часть разработки ждала бы весь анализ.
                        if any((succ.id, pid) in existing_pairs for pid in prev_ids):
                            continue
                        pair = (succ.id, pred.id)
                        if pair in existing_pairs:
                            continue
                        existing_pairs.add(pair)
                        self.db.add(
                            PhasePredecessor(
                                successor_assignment_id=succ.id,
                                predecessor_assignment_id=pred.id,
                            )
                        )
                prev_phase_rows = cur_rows

        self._link_project_stages(by_item, items_user_touched, existing_pairs)

    def _link_project_stages(self, by_item, items_user_touched, existing_pairs) -> None:
        """Discovery раньше Delivery: этапы одного проекта в одном плане.

        Первая фаза Delivery ждёт последнюю фазу Discovery. Правленные вручную
        Delivery не трогаем, как и цепочку внутри этапа.
        """
        from app.models import BacklogItem, Issue, PhasePredecessor
        from app.services.stage_rules import resolved

        if len(by_item) < 2:
            return
        rows = self.db.execute(
            select(BacklogItem.id, Issue)
            .join(Issue, Issue.id == BacklogItem.issue_id)
            .where(BacklogItem.id.in_(list(by_item)), Issue.parent_id.isnot(None))
        ).all()
        projects: Dict[str, Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
        for item_id, issue in rows:
            kind = resolved(issue)
            if kind in ("discovery", "delivery"):
                projects[issue.parent_id][kind].append(item_id)

        def edge_rows(item_id: str, last: bool) -> List[ResourcePlanAssignment]:
            phases = [ph for ph in PHASE_ORDER if by_item[item_id].get(ph)]
            if not phases:
                return []
            rows_ = by_item[item_id][phases[-1] if last else phases[0]]
            return [max(rows_, key=lambda x: x.part_number or 1)] if last else rows_

        for kinds in projects.values():
            for disc in kinds.get("discovery", []):
                tail = edge_rows(disc, last=True)
                for deliv in kinds.get("delivery", []):
                    if deliv in items_user_touched or not tail:
                        continue
                    pred = tail[0]
                    for succ in edge_rows(deliv, last=False):
                        pair = (succ.id, pred.id)
                        if not succ.id or not pred.id or pair in existing_pairs:
                            continue
                        existing_pairs.add(pair)
                        self.db.add(PhasePredecessor(
                            successor_assignment_id=succ.id,
                            predecessor_assignment_id=pred.id,
                        ))

    def _load_predecessors(self, plan_id: str) -> Dict[str, List[str]]:
        """Загрузить рёбра предшественников плана: {succ_id: [pred_id, ...]}."""
        from app.models import PhasePredecessor

        rows = (
            self.db.execute(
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
        out: Dict[str, List[str]] = defaultdict(list)
        for r in rows:
            out[r.successor_assignment_id].append(r.predecessor_assignment_id)
        return out

    def _topological_order(
        self,
        assignments: List[ResourcePlanAssignment],
        preds: Dict[str, List[str]],
    ) -> List[ResourcePlanAssignment]:
        """Kahn — топологическая сортировка по графу preds. Cycle → ValueError.

        O(N+E): precomputed adjacency list для прохода по successor'ам вместо
        повторного скана preds.items() на каждом dequeue.
        """
        by_id: Dict[str, ResourcePlanAssignment] = {a.id: a for a in assignments if a.id}
        indeg: Dict[str, int] = {aid: 0 for aid in by_id}
        # adj: predecessor_id → [successor_ids]
        adj: Dict[str, List[str]] = defaultdict(list)
        for succ_id, p_list in preds.items():
            if succ_id not in by_id:
                continue
            for p_id in p_list:
                if p_id in by_id:
                    indeg[succ_id] += 1
                    adj[p_id].append(succ_id)
        from collections import deque

        queue: deque[str] = deque(aid for aid, d in indeg.items() if d == 0)
        result: List[ResourcePlanAssignment] = []
        while queue:
            aid = queue.popleft()
            result.append(by_id[aid])
            for succ_id in adj.get(aid, []):
                indeg[succ_id] -= 1
                if indeg[succ_id] == 0:
                    queue.append(succ_id)
        if len(result) != len(by_id):
            raise ValueError("phase predecessor cycle detected")
        return result

    def _shift_to_obey_predecessors(
        self,
        assignments: List[ResourcePlanAssignment],
        preds: Dict[str, List[str]],
        q_start: date,
        q_end: date,
        alloc_by_item: Optional[Dict[str, ScenarioAllocation]] = None,
        remaining: Optional[Dict[str, Dict[date, float]]] = None,
        preempt_locked: Optional[Dict[str, set]] = None,
        original_avail: Optional[Dict[str, Dict[date, float]]] = None,
        unlaid: Optional[set] = None,
    ) -> None:
        """Сдвинуть start/end по графу preds, сохраняя длительность фазы.

        Walks in topological order. Сдвиг применяется ТОЛЬКО для назначений
        с явными предшественниками — если у фазы preds=[], раскладку оставляет
        allocator (учитывает доступность сотрудника + порядок приоритета). Это
        важно: иначе topo-сдвиг втащил бы все analyst-фазы к q_start, наплодив
        перегрузок и сломав порядок приоритетов между инициативами.

        Двигает только тогда, когда start_date РАНЬШЕ требуемого preds (вперёд)
        или ПОЗЖЕ (назад) — для случая, когда пользователь rewires цепочку,
        делая фазу параллельной (qa→analyst вместо qa→dev). Pinned-start
        зафиксирован пользователем явно — не двигаем. Pinned-split — только
        структурный маркер «фаза разбита на части», даты должны течь по
        графу предшественников.

        ``unlaid`` — id строк, которым после сдвига не нашлось ни одного дня
        (раскладка снята): их часы не размещены, это видит конфликт
        «не размещено». Удачная повторная раскладка строку оттуда убирает.
        """
        order = self._topological_order(assignments, preds)
        by_id = {a.id: a for a in assignments if a.id}
        for a in order:
            if a.pinned_start:
                continue
            if a.start_date is None or a.end_date is None:
                continue
            pred_ids = preds.get(a.id, [])
            if not pred_ids:
                # Без предшественников — оставляем allocator-выбор. Не двигаем
                # к q_start, чтобы не ломать порядок приоритетов.
                continue
            starts = [
                _earliest_after(by_id[pid], a)
                for pid in pred_ids
                if pid in by_id and by_id[pid].end_date
            ]
            if not starts:
                continue
            new_start = max(starts)
            if new_start == a.start_date:
                # Для QA при delta=0 всё равно проверяем дрифт
                # daily_hours_json vs hours_allocated: после cascade-split
                # daily мог остаться от старого compute, когда часы брались
                # из item-total `_phase_hours`. Пропуск тут оставлял QA-part
                # с раскладкой 20ч при hours_allocated=7.5ч.
                if a.phase == "qa" and a.hours_allocated and a.hours_allocated > 0:
                    try:
                        _cur = json.loads(a.daily_hours_json) if a.daily_hours_json else {}
                        _cur_sum = sum(float(v) for v in _cur.values())
                    except (json.JSONDecodeError, ValueError):
                        _cur_sum = -1.0
                    if abs(_cur_sum - float(a.hours_allocated)) <= 0.01:
                        continue
                    # fall through → QA-ветка пересоберёт раскладку
                else:
                    continue
            duration = (a.end_date - a.start_date).days
            delta = (new_start - a.start_date).days
            if new_start > q_end:
                new_start = q_end
            a.start_date = new_start
            new_end = new_start + timedelta(days=duration)
            if new_end > q_end:
                new_end = q_end
            a.end_date = new_end

            # QA — часы-only без сотрудника; blind-shift ключей daily_hours_json
            # на delta дней может выбросить их на выходные/праздники (если
            # оригинальный layout заканчивается в пятницу, то ключи
            # вида Mon/Tue/Wed + delta → Sat/Sun). Пересчитываем layout
            # по производственному календарю с нуля от нового new_start.
            if a.phase == "qa":
                item_obj = self.db.get(BacklogItem, a.backlog_item_id)
                # Часы QA берём из самой этой строки (a.hours_allocated), а не
                # из item-level _phase_hours. Иначе для split-QA каждая часть
                # пересчитывалась бы на ПОЛНЫЕ часы инициативы (например, для
                # 3 частей по 5ч/7.5ч/7.5ч из суммарных 20ч `_phase_hours`
                # вернул бы 20 и каждая часть раздулась бы в 3-4 рабочих дня,
                # перекрывая соседние и стартуя раньше окончания своих
                # предшественников dev part N).
                qa_hours = float(a.hours_allocated or 0.0)
                if qa_hours > 0.0:
                    qa_inv = (
                        self._involvement_for_phase(item_obj, "qa") or 1.0
                        if item_obj else 1.0
                    )
                    # Загружаем аномалии производственного календаря для окна
                    # [new_start, q_end]
                    cal_rows = (
                        self.db.execute(
                            select(ProductionCalendarDay).where(
                                and_(
                                    ProductionCalendarDay.date >= new_start,
                                    ProductionCalendarDay.date <= q_end,
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    cal_anomalies: Dict[date, float] = {
                        row.date: row.hours for row in cal_rows
                    }

                    # TODO(Task 3 of plan 2026-05-20): replace this greedy QA-fill
                    # with a call to self._extend_window_for_hours(...). Same algorithm, dedupe.
                    def _cal_hours(d: date) -> float:
                        h = cal_anomalies.get(d)
                        if h is None:
                            return DEFAULT_HOURS_PER_DAY if d.weekday() < 5 else 0.0
                        return h

                    qa_daily: Dict[date, float] = {}
                    remaining_h = qa_hours
                    cursor = new_start
                    while remaining_h > 0.001 and cursor <= q_end:
                        avail_h = _cal_hours(cursor) * qa_inv
                        if avail_h > 0:
                            take = min(remaining_h, avail_h)
                            qa_daily[cursor] = take
                            remaining_h -= take
                        cursor += timedelta(days=1)

                    if qa_daily:
                        a.start_date = min(qa_daily.keys())
                        a.end_date = max(qa_daily.keys())
                        a.daily_hours_json = json.dumps(
                            {d.isoformat(): h for d, h in qa_daily.items()}
                        )
                        if unlaid is not None:
                            unlaid.discard(a.id)
                    else:
                        a.daily_hours_json = "{}"
                        if unlaid is not None:
                            unlaid.add(a.id)
                continue

            # Non-QA фаза (analyst/dev/opo): пересобрать раскладку через
            # allocator от new_start, а не блайнд-сдвигать ключи daily_hours_json.
            # Блайнд-сдвиг роняет дни на выходные/отпуска нового владельца,
            # потому что timedelta(days=delta) не смотрит ни на производственный
            # календарь, ни на Absence сотрудника.
            if (
                remaining is not None
                and a.employee_id
                and a.hours_allocated
                and a.hours_allocated > 0
                and a.employee_id in remaining
            ):
                # Откатить вклад этой фазы в remaining: возвращаем только те
                # часы, что списала ИМЕННО она (из old daily_hours_json), —
                # не полную исходную ёмкость дня. Иначе если в день уже
                # положилась другая фаза/инициатива через spillover (last-day
                # leftover консьюмится частично, остаток остаётся для младшей
                # инициативы), restore затрёт её consumption и allocator
                # сядет в тот же день вторым слоем → «Перекрывают день»
                # по всему окну, бар штрихуется целиком.
                emp_days = remaining[a.employee_id]
                orig_days = (original_avail or {}).get(a.employee_id, {})
                try:
                    old_daily = json.loads(a.daily_hours_json) if a.daily_hours_json else {}
                except json.JSONDecodeError:
                    old_daily = {}
                for k, h_used in old_daily.items():
                    try:
                        d_old = date.fromisoformat(k)
                    except ValueError:
                        continue
                    if d_old not in orig_days:
                        continue
                    current = emp_days.get(d_old, 0.0)
                    emp_days[d_old] = min(orig_days[d_old], current + float(h_used))

                item_obj = self.db.get(BacklogItem, a.backlog_item_id) if a.backlog_item_id else None
                inv = (
                    self._involvement_for_phase(item_obj, a.phase, a.employee_id)
                    if item_obj
                    else None
                )
                parallel_n = _resolve_parallel_count_legacy(item_obj, a.phase) if item_obj else 1
                phase_cap = self._daily_role_capacity(
                    avail_hours=8.0,
                    involvement=inv,
                    parallel_count=parallel_n,
                )
                segments, new_daily = self._allocate_hours_with_breakdown(
                    a.employee_id,
                    float(a.hours_allocated),
                    new_start,
                    q_end,
                    remaining,
                    daily_capacity=phase_cap,
                    preempt_locked=preempt_locked,
                    original_capacity=original_avail,
                )
                if segments and new_daily:
                    a.start_date = segments[0][0]
                    a.end_date = segments[-1][1]
                    a.daily_hours_json = json.dumps(
                        {d.isoformat(): h for d, h in new_daily.items()}
                    )
                    if unlaid is not None:
                        unlaid.discard(a.id)
                else:
                    a.daily_hours_json = "{}"
                    if unlaid is not None:
                        unlaid.add(a.id)

    def split_assignment(
        self,
        assignment_id: str,
        parts_hours: List[float],
        cascade: bool,
    ) -> Tuple[List[ResourcePlanAssignment], List[ResourcePlanAssignment]]:
        """Разбить single-part фазу на N частей. Возвращает (parts, cascaded).

        - parts_hours: список часов на каждую часть (2..10).
        - cascade=True: пропорционально дробит downstream-фазы того же item.
        - Сумма parts_hours должна совпадать с hours_allocated исходной фазы.
        - Каждый кусок наследует employee_id, помечается pinned_split=True.
        - Между частями ставятся PhasePredecessor part[i] ← part[i-1].
        """
        from app.models.phase_predecessor import PhasePredecessor

        a = self.db.get(ResourcePlanAssignment, assignment_id)
        if not a:
            raise ValueError("assignment not found")
        split_plan = self.db.get(ResourcePlan, a.plan_id)
        if split_plan:
            self._load_plan_context(split_plan)
        if a.part_number != 1:
            raise ValueError("can split only single-part phase")
        if a.pinned_split:
            raise ValueError("phase already split (pinned_split=True)")
        siblings_count = (
            self.db.execute(
                select(ResourcePlanAssignment).where(
                    ResourcePlanAssignment.plan_id == a.plan_id,
                    ResourcePlanAssignment.backlog_item_id == a.backlog_item_id,
                    ResourcePlanAssignment.phase == a.phase,
                )
            )
            .scalars()
            .all()
        )
        if len(siblings_count) > 1:
            raise ValueError("phase already split")
        if len(parts_hours) < 2 or len(parts_hours) > 10:
            raise ValueError("parts must be 2..10")
        total = float(a.hours_allocated or 0.0)
        if abs(sum(parts_hours) - total) > 0.01:
            raise ValueError(
                f"parts sum {sum(parts_hours)} != phase hours {total}"
            )

        # Cascade поверх уже разбитых downstream-фаз: автоматически сливаем
        # их обратно в одну строку, чтобы новый cascade_split нарезал
        # пропорционально свежим parts источника. Раньше блокировали с
        # «merge first or split without cascade» — пользователь не понимал
        # что делать и операция фактически становилась недоступной после
        # любого предыдущего cascade-split. OPO структурно имеет 2 строки
        # (analyst-кусок + dev-кусок) с part_number=1 — это не split.
        if cascade:
            try:
                src_idx = PHASE_ORDER.index(a.phase)
            except ValueError:
                src_idx = -1
            if src_idx >= 0:
                for ph in PHASE_ORDER[src_idx + 1 :]:
                    # max(part_number) > 1 — признак реального split.
                    # OPO структурно имеет 2 строки part_number=1
                    # (analyst-кусок + dev-кусок), это не split — не трогаем.
                    max_part = self.db.execute(
                        select(func.max(ResourcePlanAssignment.part_number)).where(
                            ResourcePlanAssignment.plan_id == a.plan_id,
                            ResourcePlanAssignment.backlog_item_id == a.backlog_item_id,
                            ResourcePlanAssignment.phase == ph,
                        )
                    ).scalar()
                    if not max_part or max_part <= 1:
                        continue
                    first_sibling = self.db.execute(
                        select(ResourcePlanAssignment)
                        .where(
                            ResourcePlanAssignment.plan_id == a.plan_id,
                            ResourcePlanAssignment.backlog_item_id == a.backlog_item_id,
                            ResourcePlanAssignment.phase == ph,
                            ResourcePlanAssignment.part_number == 1,
                        )
                    ).scalar_one_or_none()
                    if first_sibling:
                        self.merge_assignment(first_sibling.id)
                # merge_assignment делает self.db.flush() внутри, перечитывать
                # source assignment `a` не нужно — он не из downstream фаз.

        plan_id = a.plan_id
        item_id = a.backlog_item_id
        phase = a.phase
        employee_id = a.employee_id
        opo_part_value = a.opo_part
        start = a.start_date
        end = a.end_date

        # Снимок рёбер ДО удаления: при cascade-delete PhasePredecessor строки
        # уйдут, а потом надо восстановить как minimum связь
        # «внешний предшественник → part 1» и «last part → внешний successor»,
        # иначе фаза после split окажется без attachment к графу и встанет
        # на старую дату исходной строки.
        predecessor_ids_external = [
            r[0]
            for r in self.db.execute(
                select(PhasePredecessor.predecessor_assignment_id).where(
                    PhasePredecessor.successor_assignment_id == a.id
                )
            ).all()
        ]
        successor_ids_external = [
            r[0]
            for r in self.db.execute(
                select(PhasePredecessor.successor_assignment_id).where(
                    PhasePredecessor.predecessor_assignment_id == a.id
                )
            ).all()
        ]

        self.db.delete(a)
        self.db.flush()

        parts: List[ResourcePlanAssignment] = []
        prev_id: Optional[str] = None
        # Поделить даты пропорционально часам, чтобы куски шли подряд.
        if start and end:
            total_days = max(1, (end - start).days + 1)
        else:
            total_days = 0
        cursor = start
        consumed_days = 0
        for idx, h in enumerate(parts_hours, start=1):
            ratio = h / total if total > 0 else 1.0 / len(parts_hours)
            seg_days = max(1, int(round(total_days * ratio)))
            if idx == len(parts_hours) and start and end:
                seg_end = end
            elif cursor and total_days > 0:
                seg_end = cursor + timedelta(days=seg_days - 1)
            else:
                seg_end = None
            p = ResourcePlanAssignment(
                plan_id=plan_id,
                backlog_item_id=item_id,
                phase=phase,
                employee_id=employee_id,
                part_number=idx,
                opo_part=opo_part_value,
                hours_allocated=float(h),
                start_date=cursor,
                end_date=seg_end,
                pinned_split=True,
                manual_edit_at=datetime.utcnow(),
            )
            self.db.add(p)
            self.db.flush()
            parts.append(p)
            if prev_id:
                self.db.add(
                    PhasePredecessor(
                        successor_assignment_id=p.id,
                        predecessor_assignment_id=prev_id,
                    )
                )
            prev_id = p.id
            consumed_days += seg_days
            if seg_end:
                cursor = seg_end + timedelta(days=1)

        # Восстановить внешние рёбра: внешний предшественник → part 1,
        # last part → внешний successor.
        if parts and predecessor_ids_external:
            first_id = parts[0].id
            for pid in predecessor_ids_external:
                self.db.add(
                    PhasePredecessor(
                        successor_assignment_id=first_id,
                        predecessor_assignment_id=pid,
                    )
                )
        if parts and successor_ids_external:
            last_id = parts[-1].id
            for sid in successor_ids_external:
                self.db.add(
                    PhasePredecessor(
                        successor_assignment_id=sid,
                        predecessor_assignment_id=last_id,
                    )
                )

        cascaded: List[ResourcePlanAssignment] = []
        if cascade:
            cascaded = self._cascade_split(item_id, phase, parts_hours, parts)

        # Пометить план stale, чтобы фронт показал необходимость пересчёта.
        plan = self.db.get(ResourcePlan, plan_id)
        if plan:
            plan.status = "stale"
        self.db.commit()
        return parts, cascaded

    def _cascade_split(
        self,
        item_id: str,
        source_phase: str,
        proportions: List[float],
        source_parts: List[ResourcePlanAssignment],
    ) -> List[ResourcePlanAssignment]:
        """Пропорционально разбить downstream-фазы того же item.

        Каждая часть K новой downstream-фазы зависит от части K предыдущей
        разбитой фазы (PhasePredecessor) и от части K-1 той же фазы — ветки
        идут параллельно: анализ K → разработка K → тестирование K. ОПЭ не
        ветвится: все её части ждут последнюю часть предыдущей фазы.
        """
        from app.models.phase_predecessor import PhasePredecessor

        total_src = sum(proportions)
        if total_src <= 0:
            return []
        ratios = [p / total_src for p in proportions]
        try:
            src_idx = PHASE_ORDER.index(source_phase)
        except ValueError:
            return []
        downstream = PHASE_ORDER[src_idx + 1 :]
        # Backlog item может быть в нескольких планах (разные сценарии /
        # кварталы). Без фильтра по plan_id `existing` собирает строки из
        # чужих планов → len != 1 → cascade молча скипает dev/qa в текущем
        # плане.
        source_plan_id = source_parts[0].plan_id if source_parts else None
        cascaded: List[ResourcePlanAssignment] = []
        # Части предыдущей разбитой фазы: тестирование K цепляется к
        # разработке K, а не к анализу K.
        upstream = source_parts
        for phase in downstream:
            existing_q = select(ResourcePlanAssignment).where(
                ResourcePlanAssignment.backlog_item_id == item_id,
                ResourcePlanAssignment.phase == phase,
            )
            if source_plan_id is not None:
                existing_q = existing_q.where(
                    ResourcePlanAssignment.plan_id == source_plan_id
                )
            existing = self.db.execute(existing_q).scalars().all()
            if len(existing) != 1:
                continue
            orig = existing[0]
            total_h = float(orig.hours_allocated or 0.0)
            if total_h <= 0:
                continue
            plan_id = orig.plan_id
            emp_id = orig.employee_id
            start = orig.start_date
            end = orig.end_date

            hours_parts: List[float] = []
            for r in ratios[:-1]:
                hours_parts.append(round(total_h * r, 2))
            hours_parts.append(round(total_h - sum(hours_parts), 2))

            self.db.delete(orig)
            self.db.flush()

            if start and end:
                total_days = max(1, (end - start).days + 1)
            else:
                total_days = 0
            cursor = start
            prev_id: Optional[str] = None
            phase_parts: List[ResourcePlanAssignment] = []
            for idx, (h, src) in enumerate(
                zip(hours_parts, upstream), start=1
            ):
                ratio = h / total_h if total_h > 0 else 1.0 / len(hours_parts)
                seg_days = max(1, int(round(total_days * ratio)))
                if idx == len(hours_parts) and start and end:
                    seg_end = end
                elif cursor and total_days > 0:
                    seg_end = cursor + timedelta(days=seg_days - 1)
                else:
                    seg_end = None
                p = ResourcePlanAssignment(
                    plan_id=plan_id,
                    backlog_item_id=item_id,
                    phase=phase,
                    employee_id=emp_id,
                    part_number=idx,
                    hours_allocated=float(h),
                    start_date=cursor,
                    end_date=seg_end,
                    pinned_split=True,
                    manual_edit_at=datetime.utcnow(),
                )
                self.db.add(p)
                self.db.flush()
                cascaded.append(p)
                phase_parts.append(p)
                # ребро на одноимённый кусок предыдущей разбитой фазы; ОПЭ —
                # эксплуатация задачи целиком, её части ждут последнюю часть.
                self.db.add(
                    PhasePredecessor(
                        successor_assignment_id=p.id,
                        predecessor_assignment_id=(
                            upstream[-1].id if phase == "opo" else src.id
                        ),
                    )
                )
                if prev_id:
                    self.db.add(
                        PhasePredecessor(
                            successor_assignment_id=p.id,
                            predecessor_assignment_id=prev_id,
                        )
                    )
                prev_id = p.id
                if seg_end:
                    cursor = seg_end + timedelta(days=1)
            upstream = phase_parts
        return cascaded

    def merge_assignment(self, assignment_id: str) -> ResourcePlanAssignment:
        """Слить все части одной (item, phase) обратно в одну строку.

        Внешние outbound-рёбра удаляемых siblings переносятся на first.id —
        иначе CASCADE при delete теряет связи вроде `dev-part-3 → qa-part-3`,
        и после merge от cascade-split остаётся только то, что выходило из
        первой части.
        """
        from app.models import PhasePredecessor

        a = self.db.get(ResourcePlanAssignment, assignment_id)
        if not a:
            raise ValueError("assignment not found")
        merge_plan = self.db.get(ResourcePlan, a.plan_id)
        if merge_plan:
            self._load_plan_context(merge_plan)
        siblings = (
            self.db.execute(
                select(ResourcePlanAssignment)
                .where(
                    ResourcePlanAssignment.plan_id == a.plan_id,
                    ResourcePlanAssignment.backlog_item_id == a.backlog_item_id,
                    ResourcePlanAssignment.phase == a.phase,
                )
                .order_by(ResourcePlanAssignment.part_number)
            )
            .scalars()
            .all()
        )
        if len(siblings) <= 1:
            return a
        total_h = round(sum((s.hours_allocated or 0.0) for s in siblings), 2)
        first = siblings[0]
        last = siblings[-1]
        sibling_ids = {s.id for s in siblings}
        deleted_ids = {s.id for s in siblings[1:]}

        # Снимок outbound-рёбер удаляемых siblings: куда они вели наружу
        # (за пределы текущей группы siblings). Перенесём на first.id.
        outbound = (
            self.db.execute(
                select(PhasePredecessor).where(
                    PhasePredecessor.predecessor_assignment_id.in_(deleted_ids)
                )
            )
            .scalars()
            .all()
        )
        # Уже существующие outbound first.id — чтобы не плодить дубли при дедупе.
        existing_first_out = (
            self.db.execute(
                select(PhasePredecessor.successor_assignment_id).where(
                    PhasePredecessor.predecessor_assignment_id == first.id
                )
            )
            .scalars()
            .all()
        )
        first_out_set = set(existing_first_out)
        new_targets: set[str] = set()
        for edge in outbound:
            succ = edge.successor_assignment_id
            # Внутренние рёбра между siblings уйдут вместе с CASCADE — пропускаем.
            if succ in sibling_ids:
                continue
            if succ in first_out_set or succ in new_targets:
                continue
            new_targets.add(succ)

        first.part_number = 1
        first.hours_allocated = total_h
        first.pinned_split = False
        first.manual_edit_at = datetime.utcnow()
        if last.end_date and (first.end_date is None or last.end_date > first.end_date):
            first.end_date = last.end_date
        for s in siblings[1:]:
            self.db.delete(s)
        self.db.flush()  # CASCADE удалит исходные outbound siblings'ов
        for succ in new_targets:
            self.db.add(
                PhasePredecessor(
                    successor_assignment_id=succ,
                    predecessor_assignment_id=first.id,
                )
            )
        plan = self.db.get(ResourcePlan, a.plan_id)
        if plan:
            plan.status = "stale"
        self.db.commit()
        return first

    def add_predecessor(self, successor_id: str, predecessor_id: str) -> None:
        """Добавить ребро с проверкой на цикл. ValueError если цикл.

        Коммитит сама. Для bulk-обновления (несколько рёбер одновременно)
        используй set_predecessors — она атомарна по всему набору.
        """
        from app.models import PhasePredecessor

        existing = (
            self.db.execute(select(PhasePredecessor)).scalars().all()
        )
        edges: Dict[str, List[str]] = defaultdict(list)
        for e in existing:
            edges[e.successor_assignment_id].append(e.predecessor_assignment_id)
        edges[successor_id].append(predecessor_id)
        if self._has_cycle(edges):
            raise ValueError("cycle")
        self.db.add(
            PhasePredecessor(
                successor_assignment_id=successor_id,
                predecessor_assignment_id=predecessor_id,
            )
        )
        self.db.commit()

    def set_predecessors(
        self, successor_id: str, predecessor_ids: List[str]
    ) -> None:
        """Атомарно заменить весь набор предшественников у successor_id.

        Проверка цикла по полному prospective edge-set ДО вставки. Если цикл —
        ValueError, состояние БД не меняется. Коммитит сама.
        """
        from app.models import PhasePredecessor

        for pid in predecessor_ids:
            if pid == successor_id:
                raise ValueError("cycle: self-reference")

        existing = (
            self.db.execute(select(PhasePredecessor)).scalars().all()
        )
        edges: Dict[str, List[str]] = defaultdict(list)
        for e in existing:
            # Рёбра текущего successor исключаем — мы их заменяем целиком.
            if e.successor_assignment_id == successor_id:
                continue
            edges[e.successor_assignment_id].append(e.predecessor_assignment_id)
        # Полный prospective набор для successor_id
        for pid in predecessor_ids:
            edges[successor_id].append(pid)
        if self._has_cycle(edges):
            raise ValueError("cycle")

        # Только тут трогаем БД: удаляем старые, вставляем новые, один commit.
        self.db.execute(
            PhasePredecessor.__table__.delete().where(
                PhasePredecessor.successor_assignment_id == successor_id
            )
        )
        for pid in predecessor_ids:
            self.db.add(
                PhasePredecessor(
                    successor_assignment_id=successor_id,
                    predecessor_assignment_id=pid,
                )
            )
        self.db.commit()

    def _has_cycle(self, edges: Dict[str, List[str]]) -> bool:
        """DFS-обход с тремя цветами; True если граф содержит цикл."""
        WHITE, GRAY, BLACK = 0, 1, 2
        color: Dict[str, int] = defaultdict(lambda: WHITE)

        def dfs(node: str) -> bool:
            color[node] = GRAY
            for nxt in edges.get(node, []):
                if color[nxt] == GRAY:
                    return True
                if color[nxt] == WHITE and dfs(nxt):
                    return True
            color[node] = BLACK
            return False

        nodes: set[str] = set(edges.keys())
        for vs in edges.values():
            nodes.update(vs)
        for n in nodes:
            if color[n] == WHITE and dfs(n):
                return True
        return False

    # ------------------------------------------------------------------
    # Stage B — conflict detection & persistence
    # ------------------------------------------------------------------

    def _persist_conflicts(
        self,
        plan_id: str,
        detected: List[dict],
    ) -> None:
        """Upsert конфликтов по detection_key. Сохраняет status существующих.

        Удаляет конфликты которых больше нет в detected (помимо muted — они остаются).
        """
        from app.models import PlanConflict

        existing = (
            self.db.execute(select(PlanConflict).where(PlanConflict.plan_id == plan_id))
            .scalars()
            .all()
        )
        existing_by_key = {c.detection_key: c for c in existing}
        detected_keys = {d["detection_key"] for d in detected}

        for d in detected:
            key = d["detection_key"]
            if key in existing_by_key:
                c = existing_by_key[key]
                c.severity = d["severity"]
                c.message = d["message"]
                c.metric_value = d.get("metric_value")
                c.window_start = d.get("window_start")
                c.window_end = d.get("window_end")
                c.backlog_item_id = d.get("backlog_item_id")
                c.employee_id = d.get("employee_id")
                c.assignment_id = d.get("assignment_id")
            else:
                self.db.add(
                    PlanConflict(
                        plan_id=plan_id,
                        type=d["type"],
                        severity=d["severity"],
                        status="open",
                        detection_key=key,
                        message=d["message"],
                        metric_value=d.get("metric_value"),
                        window_start=d.get("window_start"),
                        window_end=d.get("window_end"),
                        backlog_item_id=d.get("backlog_item_id"),
                        employee_id=d.get("employee_id"),
                        assignment_id=d.get("assignment_id"),
                    )
                )

        for key, c in existing_by_key.items():
            if key not in detected_keys:
                # Muted-конфликт удаляем, если детектор больше не выдаёт
                # эту detection_key — причина устранена, mute больше не
                # нужен. Без этого muted-строки копились вечно.
                self.db.delete(c)

    def _build_conflict_dicts(
        self,
        plan: ResourcePlan,
        assignments: List[ResourcePlanAssignment],
        employees: List[Employee],
        q_end: date,
        borrowed: Optional[set] = None,
    ) -> List[dict]:
        """Собрать единый список dict-конфликтов для _persist_conflicts.

        Включает:
        - QUARTER_OVERFLOW (опэ-фаза заходит за квартал)
        - SPLIT_REQUIRED (part_number > 1)
        - NO_ANALYST / NO_DEV (нет ни в команде, ни среди привлечённых,
          получивших в плане фазу)
        - OVERLOAD_LIGHT/MED/HIGH из _last_leveling_events (action='escalate')
        - LEVELING_DELAY / LEVELING_REASSIGN (info — что leveler сделал)
        - LATE_START (фаза стартует позже целевой даты — slack_days < 0)
        - OUT_OF_TEAM (дни фазы вне периода участия исполнителя в команде;
          привлечённых из других команд не касается)
        """
        from datetime import datetime as _dt

        result: List[dict] = []
        item_titles: Dict[str, str] = {}
        for a in assignments:
            if a.backlog_item_id and a.backlog_item:
                item_titles[a.backlog_item_id] = a.backlog_item.title

        # QUARTER_OVERFLOW
        for a in assignments:
            if a.phase == "opo" and a.end_date and a.end_date > q_end:
                result.append(
                    {
                        "type": "QUARTER_OVERFLOW",
                        "severity": "critical",
                        "detection_key": f"QUARTER_OVERFLOW:{a.backlog_item_id}",
                        "message": f"Инициатива «{item_titles.get(a.backlog_item_id, '')}» не вмещается в квартал: ОПЭ заканчивается {a.end_date}",
                        "backlog_item_id": a.backlog_item_id,
                        "assignment_id": a.id,
                    }
                )

        # SPLIT_REQUIRED — once per item when any phase has part_number > 1
        max_part: Dict[tuple, int] = defaultdict(int)
        for a in assignments:
            max_part[(a.backlog_item_id, a.phase)] = max(
                max_part[(a.backlog_item_id, a.phase)], a.part_number
            )
        seen_split: set = set()
        for (item_id, _phase), mp in max_part.items():
            if mp > 1 and item_id not in seen_split:
                seen_split.add(item_id)
                result.append(
                    {
                        "type": "SPLIT_REQUIRED",
                        "severity": "info",
                        "detection_key": f"SPLIT_REQUIRED:{item_id}",
                        "message": f"Инициатива «{item_titles.get(item_id, '')}» разбита на части из-за заблокированного периода",
                        "backlog_item_id": item_id,
                    }
                )

        # LATE_START — slack_days < 0
        for a in assignments:
            if a.slack_days is not None and a.slack_days < 0:
                result.append(
                    {
                        "type": "LATE_START",
                        "severity": "warning",
                        "detection_key": f"LATE_START:{a.id}",
                        "message": f"Фаза «{a.phase}» инициативы «{item_titles.get(a.backlog_item_id, '')}» стартует слишком поздно (отставание {abs(a.slack_days):.0f} д.)",
                        "metric_value": float(a.slack_days),
                        "backlog_item_id": a.backlog_item_id,
                        "assignment_id": a.id,
                        "employee_id": a.employee_id,
                    }
                )

        # PREDECESSOR_VIOLATED — succ стартует раньше, чем позволяют связи:
        # до следующего дня после конца предшественника, а продолжение части
        # у того же человека — до дня его конца (см. _earliest_after).
        # Включает кейс «pinned_start выигрывает над связью» — иначе пользователь
        # не видит, что закреплённая дата нарушает граф.
        preds_map = self._load_predecessors(plan.id)
        by_id = {a.id: a for a in assignments}
        for a in assignments:
            if not a.start_date:
                continue
            pred_ids = preds_map.get(a.id, [])
            if not pred_ids:
                continue
            pred_starts = [
                _earliest_after(by_id[pid], a)
                for pid in pred_ids
                if pid in by_id and by_id[pid].end_date
            ]
            if not pred_starts:
                continue
            if a.start_date < max(pred_starts):
                result.append(
                    {
                        "type": "PREDECESSOR_VIOLATED",
                        "severity": "warning",
                        "detection_key": f"PREDECESSOR_VIOLATED:{a.id}",
                        "backlog_item_id": a.backlog_item_id,
                        "assignment_id": a.id,
                        "employee_id": a.employee_id,
                        # message сгенерит conflict_aggregator
                    }
                )

        # OUT_OF_TEAM — назначение выходит за период участия в команде плана.
        borrowed = borrowed or set()
        dated = [
            a
            for a in assignments
            if a.employee_id
            and a.employee_id not in borrowed
            and isinstance(a.start_date, date)
            and isinstance(a.end_date, date)
        ]
        if plan.team and dated:
            # Окно берём по фактическим датам назначений: member_intervals
            # обрезает отрезки участия границами запроса, и день за краем окна
            # ложно считался бы «вне команды».
            oot_start = min(a.start_date for a in dated)
            oot_end = max(a.end_date for a in dated)
            member_spans = tm.member_intervals(
                self.db, [plan.team], oot_start, oot_end
            )
            for a in dated:
                spans = member_spans.get(a.employee_id, [])
                outside = [
                    d
                    for d in _iter_days(a.start_date, a.end_date)
                    if not tm.day_in_intervals(d, spans)
                ]
                if not outside:
                    continue
                result.append(
                    {
                        "type": "OUT_OF_TEAM",
                        "severity": "critical",
                        "detection_key": f"OUT_OF_TEAM:{a.id}",
                        "metric_value": float(len(outside)),
                        "backlog_item_id": a.backlog_item_id,
                        "assignment_id": a.id,
                        "employee_id": a.employee_id,
                        "window_start": min(outside),
                        "window_end": max(outside),
                        # message сгенерит conflict_aggregator
                    }
                )

        # NO_ANALYST / NO_DEV
        ANALYST_CODES = {"аналитик", "analyst", "an"}
        DEV_CODES = {"разработчик", "developer", "dev", "rp"}
        if plan.team:
            # Привлечённый закрывает роль, только если получил в плане работу:
            # «Разработчик» из Jira, которому не хватило ёмкости, в план не попал.
            staffed = {a.employee_id for a in assignments}
            crew = [e for e in employees if e.id not in borrowed or e.id in staffed]
            has_analyst = any(
                e.role and e.role.lower() in ANALYST_CODES for e in crew
            )
            has_dev = any(e.role and e.role.lower() in DEV_CODES for e in crew)
            if not has_analyst:
                result.append(
                    {
                        "type": "NO_ANALYST",
                        "severity": "critical",
                        "detection_key": f"NO_ANALYST:{plan.team}",
                        "message": f"В команде «{plan.team}» нет аналитиков. Расписание аналитической фазы невозможно.",
                    }
                )
            if not has_dev:
                result.append(
                    {
                        "type": "NO_DEV",
                        "severity": "critical",
                        "detection_key": f"NO_DEV:{plan.team}",
                        "message": f"В команде «{plan.team}» нет разработчиков. Расписание фазы разработки невозможно.",
                    }
                )

        # Карты для resolve assignment → backlog_item / employee_id.
        assignment_by_id: Dict[str, ResourcePlanAssignment] = {
            a.id: a for a in assignments
        }
        emp_name_by_id: Dict[str, str] = {
            e.id: e.display_name or e.id for e in employees
        }

        def _emp_name(eid: Optional[str]) -> str:
            if not eid:
                return "сотрудник"
            return emp_name_by_id.get(eid, eid)

        # OVERLOAD_* + LEVELING_* from leveling events
        for ev in self._last_leveling_events:
            assignment = assignment_by_id.get(ev.assignment_id)
            bi_id = assignment.backlog_item_id if assignment else None
            assigned_emp = assignment.employee_id if assignment else None
            if ev.action == "escalate":
                pct = ev.overload_pct
                if pct > 120:
                    sev, type_ = "critical", "OVERLOAD_HIGH"
                elif pct > 110:
                    sev, type_ = "warning", "OVERLOAD_MED"
                else:
                    sev, type_ = "warning", "OVERLOAD_LIGHT"
                day = ev.affected_dates[0] if ev.affected_dates else None
                # employee_id берём с фактического исполнителя assignment.
                emp_id = assigned_emp
                emp_label = _emp_name(emp_id)
                result.append(
                    {
                        "type": type_,
                        "severity": sev,
                        "detection_key": f"{type_}:{ev.assignment_id}:{day}",
                        "message": f"{emp_label} перегружен {pct:.0f}% на {day}",
                        "metric_value": pct,
                        "assignment_id": ev.assignment_id,
                        "backlog_item_id": bi_id,
                        "employee_id": emp_id,
                        "window_start": _dt.combine(day, _dt.min.time())
                        if day
                        else None,
                        "window_end": _dt.combine(day, _dt.min.time()) if day else None,
                    }
                )
            elif ev.action == "delay":
                day = ev.affected_dates[0] if ev.affected_dates else None
                emp_label = _emp_name(assigned_emp)
                item_label = item_titles.get(bi_id, "") if bi_id else ""
                msg = (
                    f"«{item_label}» сдвинута на {ev.delta_days} д. для разрешения "
                    f"перегрузки {emp_label}"
                    if item_label
                    else f"Сдвиг на {ev.delta_days} д. для разрешения перегрузки {emp_label}"
                )
                result.append(
                    {
                        "type": "LEVELING_DELAY",
                        "severity": "info",
                        "detection_key": f"LEVELING_DELAY:{ev.assignment_id}:{day}",
                        "message": msg,
                        "metric_value": float(ev.delta_days),
                        "assignment_id": ev.assignment_id,
                        "backlog_item_id": bi_id,
                        "employee_id": assigned_emp,
                    }
                )
            elif ev.action == "reassign":
                from_label = _emp_name(ev.from_employee_id)
                to_label = _emp_name(ev.to_employee_id)
                item_label = item_titles.get(bi_id, "") if bi_id else ""
                msg = (
                    f"«{item_label}»: переназначено с {from_label} на {to_label}"
                    if item_label
                    else f"Переназначено с {from_label} на {to_label}"
                )
                result.append(
                    {
                        "type": "LEVELING_REASSIGN",
                        "severity": "info",
                        "detection_key": f"LEVELING_REASSIGN:{ev.assignment_id}",
                        "message": msg,
                        "assignment_id": ev.assignment_id,
                        "backlog_item_id": bi_id,
                        "employee_id": ev.to_employee_id,
                    }
                )

        return result

    def _unplaced_conflict_dicts(
        self,
        items: List[BacklogItem],
        assignments: List[ResourcePlanAssignment],
        alloc_by_item: Dict[str, ScenarioAllocation],
        skip: set,
        executors: Dict[str, Dict[str, Optional[str]]],
        unstaffed: Dict[Tuple[str, str], Dict[str, float]],
        team_gaps: set,
        unlaid: set,
        pinned_start: Optional[set] = None,
    ) -> List[dict]:
        """UNPLACED_HOURS: у инициативы разложены не все часы фаз — одна запись на неё.

        Фаза недоразложена, если часы не влезли в окно (квартал + месяц
        запаса) — в том числе следом за предыдущей фазой, упёршейся в конец
        окна, или после сдвига связью туда, где у исполнителя нет дней
        (``unlaid``), — или у неё нет исполнителя (``unstaffed``: часы по ролям).
        Часы без исполнителя роли, отсутствие которой в команде уже отмечено
        командным конфликтом (``team_gaps``: «Нет аналитика» / «Нет
        разработчика»), по каждой задаче не повторяются и из нужного
        вычитаются: у ОПЭ без аналитика проверяется часть разработчика.
        Фазы, закреплённые пользователем разбивкой (``skip``), не
        проверяются: их объём он задал сам. Фаза с закреплённой датой начала
        (``pinned_start``) сверяется с часами своих же строк: с этой даты их
        не хватило — «не поместилось в свободные дни исполнителя» (у
        тестирования — «в рабочие дни с закреплённой даты»).

        Сообщение перечисляет недоразложенные фазы по порядку: «Анализ 16 из
        40 ч; Разработка 0 из 40 ч — не поместилось в квартал и месяц
        запаса»; фазы без исполнителя — с пометкой «нет исполнителя».
        ``metric_value`` — сколько часов не разложено всего.
        """
        pinned_start = pinned_start or set()
        placed: Dict[Tuple[str, str], float] = defaultdict(float)
        # Закреплённая по дате фаза должна разложить часы своих же строк.
        pinned_need: Dict[Tuple[str, str], float] = defaultdict(float)
        first_row: Dict[Tuple[str, str], ResourcePlanAssignment] = {}
        for a in assignments:
            key = (a.backlog_item_id, a.phase)
            placed[key] += _placed_hours(a, unlaid)
            if key in pinned_start:
                pinned_need[key] += float(a.hours_allocated or 0.0)
            first_row.setdefault(key, a)

        def _h(v: float) -> str:
            return f"{round(v, 1):g}"

        # Командный конфликт, который уже говорит, что исполнителя роли нет.
        gap_of = {"analyst": "NO_ANALYST", "dev": "NO_DEV"}
        out: List[dict] = []
        for item in items:
            short: List[Tuple[str, str]] = []  # (причина, «Фаза X из Y ч»)
            missing = 0.0
            emp_id: Optional[str] = None
            assignment_id: Optional[str] = None
            for phase in PHASE_ORDER:
                key = (item.id, phase)
                roles: Dict[str, float] = {}
                gap_roles: set = set()
                if key in pinned_start:
                    need = pinned_need[key]
                elif key in skip:
                    continue
                else:
                    need = self._phase_hours(item, phase, alloc_by_item)
                    roles = unstaffed.get(key, {})
                    gap_roles = {r for r in roles if gap_of[r] in team_gaps}
                    need -= sum(roles[r] for r in gap_roles)
                got = placed.get(key, 0.0)
                if need <= 0 or got + 0.01 >= need:
                    continue
                if key in pinned_start:
                    # У тестирования исполнителя нет — только рабочие дни.
                    reason = (
                        "не поместилось в рабочие дни с закреплённой даты"
                        if phase == "qa"
                        else "не поместилось в свободные дни исполнителя"
                    )
                elif set(roles) - gap_roles:
                    reason = "нет исполнителя"
                else:
                    reason = "не поместилось в квартал и месяц запаса"
                short.append(
                    (reason, f"{PHASE_LABEL.get(phase, phase)} {_h(got)} из {_h(need)} ч")
                )
                missing += need - got
                row = first_row.get(key)
                if assignment_id is None and row is not None:
                    assignment_id = row.id
                if emp_id is None:
                    emp_id = (
                        row.employee_id
                        if row is not None
                        else executors.get(phase, {}).get(item.id)
                    )
            if not short:
                continue
            # Подряд идущие фазы с одной причиной — одним перечнем.
            message = "; ".join(
                "; ".join(text for _, text in run) + f" — {reason}"
                for reason, run in groupby(short, key=lambda s: s[0])
            )
            out.append(
                {
                    "type": "UNPLACED_HOURS",
                    "severity": "critical",
                    "detection_key": f"UNPLACED_HOURS:{item.id}",
                    "message": message,
                    "metric_value": round(missing, 2),
                    "backlog_item_id": item.id,
                    "assignment_id": assignment_id,
                    "employee_id": emp_id,
                }
            )
        return out
