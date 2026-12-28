"""База ресурса команды — посуточная матрица доступных часов.

Для каждого сотрудника команды вычисляет количество «проектных» часов на
каждый рабочий день квартала: вычитает дни отсутствия и процент нормы,
занятый обязательными работами (только те виды работ, у которых
``subtracts_from_pool=True``). У сотрудника со своими процентами (личная
настройка на квартал) — его проценты вместо правил роли.

Используется в Этапе B планирования (Task 11): фронтенд опирается на
посуточные итоги для пересчёта ролевых ёмкостей при выборе инициатив.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Optional

from sqlalchemy.orm import Session

from app.models import (
    Absence,
    AbsenceReason,
    Employee,
    MandatoryWorkType,
    PlanningScenario,
    ProductionCalendarDay,
    Role,
    ScenarioRule,
    Team,
)
from app.services import cross_team_occupancy as cto
from app.services import normed_reserve as nr
from app.services import subgroup_shares as ss
from app.services import team_membership as tm
from app.services.personal_settings import personal_for

DEFAULT_HOURS_PER_DAY = 8.0

ROLE_PREFERRED_ORDER = ['analyst', 'dev', 'qa', 'consultant', 'project_manager']


def counts_qa(db: Session, team: Optional[str]) -> bool:
    """Учитывает ли команда тестировщиков в сценариях (выключатель реестра команд).

    Единственный источник ответа для сводки, посуточной базы и выгрузки
    сценария. Команды нет в реестре — не учитывает.
    """
    if not team:
        return False
    return bool(db.query(Team.counts_qa).filter(Team.name == team).scalar())


@dataclass
class WorkTypeSummaryRow:
    """Строка разбивки по одному виду обязательных работ."""

    work_type_id: str
    work_type_label: str
    hours_by_role: dict[str, float]           # role_code -> часы (0 если нет правила)
    pct_by_role: dict[str, Optional[float]]   # role_code -> % (None если нет правила)
    total_hours: float
    subtracts_from_pool: bool


@dataclass
class ResourceSummary:
    """Сводная разбивка ресурса команды по видам обязательных работ и ролям."""

    year: int
    quarter: int
    team: str
    roles: list[str]                           # упорядоченные коды ролей в команде
    role_employee_names: dict[str, list[str]]  # role_code -> отсортированные имена
    gross_by_role: dict[str, float]            # норма-часы до вычета обязательных
    gross_total: float
    work_type_rows: list[WorkTypeSummaryRow]   # только subtracts_from_pool=True
    available_by_role: dict[str, float]        # после вычета обязательных
    available_total: float
    external_qa_hours: Optional[float]
    calendar_gross_by_role: dict[str, float]          # production calendar hours, no deductions
    absence_days_by_employee: list[dict]               # [{employee_id, display_name, role, planned_days, unplanned_days}]
    # Разрез по группам внутри команды. Пусто, если у команды выключен
    # признак деления — тогда сценарий выглядит как до правки.
    subgroups: list[dict]                              # [{id, name}] в порядке сортировки
    gross_by_subgroup_role: dict[str, dict[str, float]]      # ключ "" — без группы
    available_by_subgroup_role: dict[str, dict[str, float]]  # ключ "" — без группы
    # Часы сотрудников команды, забронированные опорными планами других
    # команд квартала, где они тоже состоят (только дни, учтённые в брутто):
    # роль → часы. Вычтены из «На бэклог».
    booked_by_other_teams_by_role: dict[str, float] = field(default_factory=dict)
    # Часы сотрудников команды в опорных планах команд, которые взяли их к
    # себе (там они не состоят): роль → часы. Не вычтены — справочно.
    borrowed_by_other_teams_by_role: dict[str, float] = field(default_factory=dict)
    # Активные сотрудники команды с делением, у кого нет группы хоть в один
    # день участия в квартале: [{employee_id, display_name}]. Блокируют
    # утверждение сценария.
    ungrouped_employees: list[dict] = field(default_factory=list)
    # Нормированные работы основной команды у гостей сценария (команда у них
    # не основная), кроме «Технических задач»: роль → часы. Вычтены из «На бэклог».
    primary_normed_by_role: dict[str, float] = field(default_factory=dict)
    # [{employee_id, display_name, hours}] — кому и сколько, для подсказки.
    primary_normed_people: list[dict] = field(default_factory=list)
    # Выключатель команды «Тестировщики в сценариях». False — тестировщиков
    # в сводке нет вовсе, часы тестирования задач в план не идут.
    qa_counted: bool = True


@dataclass
class EmployeeDayHours:
    """Количество доступных проектных часов сотрудника за один день."""

    date: date
    hours: float


@dataclass
class EmployeeBase:
    """Посуточная база ресурса одного сотрудника."""

    employee_id: str
    display_name: str
    role: Optional[str]
    days: list[EmployeeDayHours]
    total_hours: float
    gross_hours: float                     # норма до вычета обязательных работ (после отсутствий)
    shared_with: list[str]                 # чужие команды за этот квартал
    committed_hours_all_teams: float       # часы, заложенные всеми командами
    is_overcommitted: bool                 # заложено больше календарной нормы
    # Группа внутри команды, если человек весь квартал целиком в одной группе;
    # None — деления нет, человек поделён, переведён или без группы.
    subgroup_id: Optional[str] = None
    # Часы по группам (ключ "" — дни без группы) и подписи участия в группе
    # за квартал («60%», «с 15.11»). Пусто — у команды нет деления.
    subgroup_hours: dict[str, float] = field(default_factory=dict)
    subgroup_labels: dict[str, str] = field(default_factory=dict)


@dataclass
class ResourceBase:
    """Сводная база ресурса команды на квартал."""

    year: int
    quarter: int
    team: str
    employees: list[EmployeeBase]
    role_totals: dict[str, float]           # role_code -> суммарные доступные часы
    external_qa_hours: Optional[float]       # переопределяет role_totals['qa'] если задано
    # Выключатель команды «Тестировщики в сценариях». False — их нет в составе базы.
    qa_counted: bool = True


class ResourceBaseService:
    """Вычисляет посуточную матрицу доступных часов для команды в рамках сценария.

    Логика:
    - Берёт активных сотрудников команды (через ``EmployeeTeam``).
    - Для каждого рабочего дня квартала вычитает дни отсутствия.
    - Уменьшает оставшиеся часы на долю обязательных работ (``ScenarioRule``)
      только если ``MandatoryWorkType.subtracts_from_pool=True``.
    - Если у сценария задан ``external_qa_hours``, он заменяет сумму по роли «qa».
    """

    QUARTER_MONTHS = {1: (1, 2, 3), 2: (4, 5, 6), 3: (7, 8, 9), 4: (10, 11, 12)}

    def __init__(self, db: Session) -> None:
        self.db = db

    def compute(self, scenario: PlanningScenario) -> ResourceBase:
        """Вычислить базу ресурса для переданного сценария."""
        year = scenario.year
        q = int(str(scenario.quarter).replace("Q", ""))
        team = scenario.team
        months = self.QUARTER_MONTHS[q]
        period_start = date(year, months[0], 1)
        last_m = months[-1]
        next_year = year + 1 if last_m == 12 else year
        next_month = 1 if last_m == 12 else last_m + 1
        period_end = date(next_year, next_month, 1)  # exclusive upper bound

        # --- сотрудники команды (все, кто пересёкся с кварталом) ---
        # period_end — исключающая граница, для member_intervals нужна включающая
        last_day = period_end - timedelta(days=1)
        intervals = tm.member_intervals(self.db, [team], period_start, last_day)
        qa_on = counts_qa(self.db, team)
        ext_qa = scenario.external_qa_hours if qa_on else None
        employees = [
            e for e in self.db.query(Employee)
            .filter(Employee.id.in_(list(intervals.keys())), Employee.is_active == True)  # noqa: E712
            .all()
            if qa_on or e.role != "qa"
        ]
        # Часы, забронированные на этих людей опорными планами других команд,
        # по правилу «сначала домашняя команда» (см. `cto.subtractable`):
        # брони команд, которые подстраиваются под эту, базу не уменьшают.
        subtracted = cto.subtractable(
            cto.external_bookings(
                self.db,
                team=team,
                year=year,
                quarter=q,
                employee_ids=[e.id for e in employees],
                start=period_start,
                end=last_day,
            ),
            set(),
        )
        booked = cto.daily_totals(subtracted)
        # Гость (команда у него не основная): правила сценария день не режут,
        # его нормированные работы — основной команды, по дням как брони.
        guests, guest_normed = self._guest_normed(
            team, employees, subtracted, year, q, period_start, last_day
        )

        # --- карта аномалий производственного календаря ---
        # Только аномалии (праздники, переносы, сокращённые дни) хранятся в БД.
        # Для остальных дней: Пн-Пт = 8 ч, Сб-Вс = 0.
        cal_overrides: dict[date, float] = {
            row.date: float(row.hours)
            for row in self.db.query(ProductionCalendarDay).filter(
                ProductionCalendarDay.date >= period_start,
                ProductionCalendarDay.date < period_end,
            ).all()
        }
        cal_is_workday: dict[date, bool] = {
            row.date: bool(row.is_workday)
            for row in self.db.query(ProductionCalendarDay).filter(
                ProductionCalendarDay.date >= period_start,
                ProductionCalendarDay.date < period_end,
            ).all()
        }

        def day_hours(d: date) -> float:
            """Норма часов для дня с учётом производственного календаря."""
            if d in cal_overrides:
                return cal_overrides[d]
            # Fallback: Пн-Пт = 8 ч, Сб-Вс = 0 ч
            return DEFAULT_HOURS_PER_DAY if d.weekday() < 5 else 0.0

        # --- доля нормы после обязательных работ (subtracts_from_pool=True) ---
        personal = self._personal_normed([e.id for e in employees], year, q)
        personal.update({g: {} for g in guests})
        pool_share = self._pool_share(scenario, personal)

        # --- итерация по сотрудникам ---
        # Кто из состава ещё числится в других командах этого же квартала.
        shared_map = tm.shared_members(self.db, [team], period_start, last_day)
        # Распределение по группам. Пусто, если деления нет.
        has_groups = bool(ss.team_subgroups(self.db, team))
        share_records = (
            ss.load_team(self.db, team, [e.id for e in employees]) if has_groups else {}
        )
        result_emps: list[EmployeeBase] = []
        role_totals: dict[str, float] = {}
        abs_by_emp = self._absences_by_emp(employees, period_start, period_end)

        for e in employees:
            # Отсутствия сотрудника, пересекающиеся с кварталом
            abs_ranges = abs_by_emp.get(e.id, [])

            emp_intervals = intervals.get(e.id, [])
            records = share_records.get(e.id, [])
            # Часы по группам: день делится по доле человека в этот день.
            by_group: dict[str, float] = {}

            days_out: list[EmployeeDayHours] = []
            gross = 0.0
            cur = period_start
            while cur < period_end:
                norm = day_hours(cur)
                if norm <= 0.0:
                    cur += timedelta(days=1)
                    continue

                # Дни вне периодов участия в команде не дают ресурса
                if not tm.day_in_intervals(cur, emp_intervals):
                    cur += timedelta(days=1)
                    continue

                # Проверка отсутствия: end_date ВКЛЮЧИТЕЛЬНО (как в CapacityService)
                on_absence = any(
                    a.start_date <= cur <= a.end_date for a in abs_ranges
                )
                if on_absence:
                    cur += timedelta(days=1)
                    continue

                # Норма до вычета обязательных работ — для подписи «норма» на
                # фронте; личный процент обязательных работ у человека может
                # отличаться от среднего по роли, поэтому это не то же самое,
                # что валовая норма роли / число людей.
                gross += norm

                pct = pool_share(e)

                # Обязательные работы — от полной нормы, брони других команд —
                # поверх, не ниже нуля.
                taken = booked.get(e.id, {}).get(cur, 0.0)
                taken += guest_normed.get(e.id, {}).get(cur, 0.0)
                hours = round(max(0.0, norm * pct - taken), 2)
                days_out.append(EmployeeDayHours(date=cur, hours=hours))
                if has_groups:
                    for key, part in ss.split_hours(records, cur, hours).items():
                        by_group[key] = by_group.get(key, 0.0) + part
                cur += timedelta(days=1)

            total = round(sum(d.hours for d in days_out), 2)
            others = shared_map.get(e.id, [])
            # Часы, заложенные всеми командами: своя база + столько же за каждую
            # чужую команду, где сотрудник числится в этом же квартале.
            # Норматива деления нет, поэтому считаем «полный человек в каждой».
            committed = round(total * (1 + len(others)), 2)
            calendar_norm = 0.0
            cur_n = period_start
            while cur_n < period_end:
                if tm.day_in_intervals(cur_n, emp_intervals):
                    calendar_norm += day_hours(cur_n)
                cur_n += timedelta(days=1)
            # Группы и подписи — по дням участия внутри квартала: у пришедшего
            # или ушедшего посреди квартала нет дней вне команды.
            groups: set[str] = set()
            labels: dict[str, str] = {}
            if has_groups:
                lo, hi = ss.membership_bounds(emp_intervals)
                groups = ss.groups_between(records, lo, hi)
                labels = {g: ss.group_label(records, g, lo, hi) for g in groups}
                # ``ss.ungrouped_members`` считает человека «без группы», если
                # запись не покрывает первый день его участия в квартале —
                # даже когда этот день нерабочий (например, январские
                # праздники) и цикл по дням ниже ни разу не дойдёт до
                # ``split_hours`` с пустой долей, поэтому ключ "" в ``by_group``
                # сам не появится. Дублируем то же правило здесь: иначе
                # сводка ресурса покажет человека «целиком в одной группе»
                # (subgroup_id) там, где утверждение сценария уже блокирует
                # его как «без группы».
                if ss.record_on(records, lo) is None:
                    by_group.setdefault("", 0.0)
            for g in groups:
                by_group.setdefault(g, 0.0)
            result_emps.append(
                EmployeeBase(
                    employee_id=e.id,
                    display_name=e.display_name,
                    role=e.role,
                    days=days_out,
                    total_hours=total,
                    gross_hours=round(gross, 2),
                    shared_with=others,
                    committed_hours_all_teams=committed,
                    is_overcommitted=committed > round(calendar_norm, 2) + 0.01,
                    subgroup_id=(
                        next(iter(groups))
                        if len(groups) == 1 and "" not in by_group
                        else None
                    ),
                    subgroup_hours={k: round(v, 2) for k, v in by_group.items()},
                    subgroup_labels=labels,
                )
            )
            if e.role:
                role_totals[e.role] = role_totals.get(e.role, 0.0) + total

        # external_qa_hours переопределяет сумму по роли «qa»
        if ext_qa is not None:
            role_totals["qa"] = ext_qa

        return ResourceBase(
            year=year,
            quarter=q,
            team=team,
            employees=result_emps,
            role_totals=role_totals,
            external_qa_hours=ext_qa,
            qa_counted=qa_on,
        )

    def _absences_by_emp(
        self, employees: list[Employee], period_start: date, period_end: date
    ) -> dict[str, list[Absence]]:
        """Отсутствия, пересекающиеся с периодом, — одним запросом на весь состав."""
        out: dict[str, list[Absence]] = {}
        for a in self.db.query(Absence).filter(
            Absence.employee_id.in_([e.id for e in employees]),
            Absence.start_date < period_end,
            Absence.end_date >= period_start,
        ):
            out.setdefault(a.employee_id, []).append(a)
        return out

    def _personal_normed(
        self, employee_ids: list[str], year: Optional[int], quarter: int
    ) -> dict[str, dict[str, float]]:
        """Свои проценты нормированных работ на квартал: сотрудник → вид → %.

        Только у кого «свои» (пусто — нормированных работ нет); у остальных —
        правила роли, их в ответе нет. Без года — пусто, как у броней других
        команд (`cto.external_bookings`).
        """
        if not year:
            return {}
        return {
            eid: ps.normed
            for eid, ps in personal_for(self.db, employee_ids, year, quarter).items()
            if ps.normed is not None
        }

    def _guest_normed(
        self,
        team: Optional[str],
        employees: list[Employee],
        subtracted: list,
        year: Optional[int],
        quarter: int,
        start: date,
        end: date,
    ) -> tuple[set[str], dict[str, dict[date, float]]]:
        """Гости сценария (команда у них не основная) и нормированные работы
        их основной команды по дням — одна раскладка для базы и сводки."""
        guests = cto.guest_ids(self.db, team, start, end, [e.id for e in employees])
        if not guests or not year:
            return guests, {}
        return guests, nr.guest_normed_by_day(
            self.db,
            [e for e in employees if e.id in guests],
            [b for b in subtracted if b.employee_id in guests],
            year,
            quarter,
            start,
            end,
        )

    def _pool_share(
        self, scenario: PlanningScenario, personal_normed: dict[str, dict[str, float]]
    ) -> Callable[[Employee], float]:
        """Доля нормы дня сотрудника, остающаяся на проекты после обязательных работ.

        Считаются только виды работ с ``subtracts_from_pool=True``; правила на
        роль заменяют общие (role=None), свои проценты сотрудника
        (``personal_normed``) — правила роли. Та же доля режет посуточную базу
        и ограничивает вычет броней других команд в сводке.
        """
        sub_wt_ids = {
            w.id
            for w in self.db.query(MandatoryWorkType)
            .filter(MandatoryWorkType.subtracts_from_pool == True)  # noqa: E712
            .all()
        }
        if not sub_wt_ids:
            rules: list[ScenarioRule] = []
        else:
            rules = (
                self.db.query(ScenarioRule)
                .filter(
                    ScenarioRule.scenario_id == scenario.id,
                    ScenarioRule.work_type_id.in_(sub_wt_ids),
                )
                .all()
            )

        # percent_of_norm по роли: role=None — фоллбэк для всех
        fallback_pct = sum(r.percent_of_norm for r in rules if r.role is None)
        by_role_pct: dict[str, float] = {}
        for r in rules:
            if r.role:
                by_role_pct[r.role] = by_role_pct.get(r.role, 0.0) + r.percent_of_norm

        def share(e: Employee) -> float:
            role = e.role
            own = personal_normed.get(e.id)
            if own is not None:
                pct = sum(p for wt, p in own.items() if wt in sub_wt_ids)
            else:
                pct = by_role_pct[role] if role and role in by_role_pct else fallback_pct
            # Зажимаем в [0.0, 1.0] для защиты от некорректных данных правил
            return min(1.0, max(0.0, 1.0 - pct / 100.0))

        return share

    def compute_summary(self, scenario: PlanningScenario) -> ResourceSummary:
        """Сводная разбивка: норма-часы → обязательные работы → на бэклог, по ролям."""
        year = scenario.year
        q = int(str(scenario.quarter).replace("Q", ""))
        team = scenario.team
        months = self.QUARTER_MONTHS[q]
        period_start = date(year, months[0], 1)
        last_m = months[-1]
        next_year = year + 1 if last_m == 12 else year
        next_month = 1 if last_m == 12 else last_m + 1
        period_end = date(next_year, next_month, 1)

        # --- сотрудники команды (все, кто пересёкся с кварталом) ---
        last_day = period_end - timedelta(days=1)
        intervals = tm.member_intervals(self.db, [team], period_start, last_day)
        # Роли с выключенным «В планировании» не входят ни в один итог — как в
        # карточке «Ресурс команды»; иначе таблица и разрез по группам больше неё.
        outside_planning = {
            code for (code,) in self.db.query(Role.code).filter(
                Role.counts_in_planning == False  # noqa: E712
            )
        }
        # Выключатель команды: без него тестировщики — как роль вне планирования,
        # а заданные часы внешнего тестировщика не действуют.
        qa_on = counts_qa(self.db, team)
        ext_qa = scenario.external_qa_hours if qa_on else None
        if not qa_on:
            outside_planning.add("qa")
        employees = [
            e for e in self.db.query(Employee)
            .filter(Employee.id.in_(list(intervals.keys())), Employee.is_active == True)  # noqa: E712
            .all()
            if e.role not in outside_planning
        ]

        # --- производственный календарь ---
        cal_overrides: dict[date, float] = {
            row.date: float(row.hours)
            for row in self.db.query(ProductionCalendarDay).filter(
                ProductionCalendarDay.date >= period_start,
                ProductionCalendarDay.date < period_end,
            ).all()
        }

        def day_hours(d: date) -> float:
            if d in cal_overrides:
                return cal_overrides[d]
            return DEFAULT_HOURS_PER_DAY if d.weekday() < 5 else 0.0

        # --- виды обязательных работ (все активные) ---
        work_types = (
            self.db.query(MandatoryWorkType)
            .filter(MandatoryWorkType.is_active == True)  # noqa: E712
            .order_by(MandatoryWorkType.sort_order.asc().nullsfirst())
            .all()
        )
        wt_ids = {wt.id for wt in work_types}

        # --- правила сценария для этих видов работ ---
        rules: list[ScenarioRule] = []
        if wt_ids:
            rules = (
                self.db.query(ScenarioRule)
                .filter(
                    ScenarioRule.scenario_id == scenario.id,
                    ScenarioRule.work_type_id.in_(wt_ids),
                )
                .all()
            )

        # Словарь: (work_type_id, role_or_None) -> pct
        rule_lookup: dict[tuple[str, Optional[str]], float] = {}
        for r in rules:
            key = (r.work_type_id, r.role)
            rule_lookup[key] = rule_lookup.get(key, 0.0) + r.percent_of_norm

        def wt_pct_for_role(wt_id: str, role: Optional[str]) -> Optional[float]:
            if role and (wt_id, role) in rule_lookup:
                return rule_lookup[(wt_id, role)]
            if (wt_id, None) in rule_lookup:
                return rule_lookup[(wt_id, None)]
            return None

        # --- брутто: производственный календарь × сотрудники (без любых вычетов) ---
        calendar_gross_by_role: dict[str, float] = {}
        for e in employees:
            emp_intervals = intervals.get(e.id, [])
            total_cal = 0.0
            cur = period_start
            while cur < period_end:
                if tm.day_in_intervals(cur, emp_intervals):
                    total_cal += day_hours(cur)
                cur += timedelta(days=1)
            if e.role:
                calendar_gross_by_role[e.role] = (
                    calendar_gross_by_role.get(e.role, 0.0) + round(total_cal, 2)
                )

        # --- брони других команд: учитываются только дни, вошедшие в брутто ---
        # Вычитаются брони по правилу «сначала домашняя команда»; брони команд,
        # которые подстраиваются под эту, — только справочно.
        bookings = cto.external_bookings(
            self.db,
            team=team,
            year=year,
            quarter=q,
            employee_ids=[e.id for e in employees],
            start=period_start,
            end=last_day,
        )
        subtracted = cto.subtractable(bookings, set())
        booked = cto.daily_totals(subtracted)
        guests, guest_normed = self._guest_normed(
            team, employees, subtracted, year, q, period_start, last_day
        )
        kept = {id(b) for b in subtracted}
        lent = cto.daily_totals(b for b in bookings if id(b) not in kept)
        booked_by_emp: dict[str, float] = {}
        lent_by_emp: dict[str, float] = {}
        personal_normed = self._personal_normed([e.id for e in employees], year, q)
        # Гостю правила сценария и свои проценты день не режут: его нормированные
        # работы — основной команды, они вычитаются как брони (см. _guest_normed).
        personal_normed.update({g: {} for g in guests})
        pool_share = self._pool_share(scenario, personal_normed)
        primary_normed_by_emp: dict[str, float] = {}

        # --- валовые часы по сотрудникам (без вычета обязательных) ---
        gross_by_emp: dict[str, float] = {}
        emp_role: dict[str, Optional[str]] = {}
        emp_name: dict[str, str] = {}

        groups = ss.team_subgroups(self.db, team)
        share_records = (
            ss.load_team(self.db, team, [e.id for e in employees]) if groups else {}
        )
        # Часы и брони по группам: день делится по доле человека в этот день.
        gross_by_emp_group: dict[str, dict[str, float]] = {}
        booked_by_emp_group: dict[str, dict[str, float]] = {}
        abs_by_emp = self._absences_by_emp(employees, period_start, period_end)

        for e in employees:
            abs_ranges = abs_by_emp.get(e.id, [])
            total = 0.0
            taken = 0.0
            normed_taken = 0.0
            lent_hours = 0.0
            emp_booked = booked.get(e.id, {})
            emp_gnormed = guest_normed.get(e.id, {})
            emp_lent = lent.get(e.id, {})
            emp_intervals = intervals.get(e.id, [])
            # Как в посуточной базе: бронь снимает не больше, чем осталось от
            # дня после обязательных работ, — иначе «На бэклог» расходится с
            # суммой базы по дням.
            share = pool_share(e)
            cur = period_start
            while cur < period_end:
                norm = day_hours(cur)
                if norm > 0 and tm.day_in_intervals(cur, emp_intervals):
                    on_absence = any(a.start_date <= cur <= a.end_date for a in abs_ranges)
                    if not on_absence:
                        total += norm
                        day_booked = min(emp_booked.get(cur, 0.0), norm * share)
                        day_normed = min(emp_gnormed.get(cur, 0.0), norm * share - day_booked)
                        day_taken = day_booked + day_normed
                        taken += day_booked
                        normed_taken += day_normed
                        lent_hours += min(emp_lent.get(cur, 0.0), norm * share)
                        if groups:
                            eg = gross_by_emp_group.setdefault(e.id, {})
                            eb = booked_by_emp_group.setdefault(e.id, {})
                            for sg_key, part in ss.split_hours(
                                share_records.get(e.id, []), cur, 1.0
                            ).items():
                                eg[sg_key] = eg.get(sg_key, 0.0) + norm * part
                                eb[sg_key] = eb.get(sg_key, 0.0) + day_taken * part
                cur += timedelta(days=1)

            gross_by_emp[e.id] = round(total, 2)
            booked_by_emp[e.id] = round(taken, 2)
            primary_normed_by_emp[e.id] = round(normed_taken, 2)
            lent_by_emp[e.id] = round(lent_hours, 2)
            emp_role[e.id] = e.role
            emp_name[e.id] = e.display_name

        # --- дни отсутствия по сотрудникам (отпуск vs прочее) ---
        reason_planned_map: dict[str, bool] = {
            r.id: r.is_planned for r in self.db.query(AbsenceReason).all()
        }
        absence_days_by_employee: list[dict] = []
        for e in employees:
            emp_intervals = intervals.get(e.id, [])
            abs_ranges = abs_by_emp.get(e.id, [])
            planned_days = 0.0
            unplanned_days = 0.0
            cur = period_start
            while cur < period_end:
                if day_hours(cur) > 0 and tm.day_in_intervals(cur, emp_intervals):
                    covering = [a for a in abs_ranges if a.start_date <= cur <= a.end_date]
                    if covering:
                        # день относим к «отпуску», если хотя бы одна покрывающая
                        # причина — плановая; иначе — к «прочему».
                        is_planned_day = any(
                            reason_planned_map.get(a.reason_id, False) for a in covering
                        )
                        if is_planned_day:
                            planned_days += 1.0
                        else:
                            unplanned_days += 1.0
                cur += timedelta(days=1)
            if planned_days > 0 or unplanned_days > 0:
                absence_days_by_employee.append({
                    "employee_id": e.id,
                    "display_name": e.display_name,
                    "role": e.role,
                    "planned_days": planned_days,
                    "unplanned_days": unplanned_days,
                })

        # --- агрегация по ролям ---
        role_employee_names: dict[str, list[str]] = {}
        gross_by_role: dict[str, float] = {}
        for emp_id, gross in gross_by_emp.items():
            role = emp_role[emp_id]
            if role:
                gross_by_role[role] = gross_by_role.get(role, 0.0) + gross
                role_employee_names.setdefault(role, []).append(emp_name[emp_id])

        for names in role_employee_names.values():
            names.sort()

        # Упорядочиваем роли по предпочтительному порядку.
        # Если задан external_qa_hours, добавляем 'qa' в список даже при отсутствии
        # ТС-сотрудников в команде — чтобы колонка Тестировщики всегда отображалась.
        base_roles = set(gross_by_role.keys())
        if ext_qa is not None:
            # Внешний QA ПОЛНОСТЬЮ замещает часы штатных QA-сотрудников —
            # так же, как в compute() (role_totals['qa'] = external_qa_hours)
            # и как описано в тултипе ExternalQaInput: «При пустом значении
            # используются часы штатных QA». Иначе верхняя таблица показывала
            # бы qa = внутренний + внешний, а правый блок — только внешний,
            # что давало расхождение у пользователя (680 vs 340).
            base_roles.add('qa')
            ext = float(ext_qa)
            gross_by_role['qa'] = ext
            calendar_gross_by_role['qa'] = ext
            role_employee_names.setdefault('qa', [])
        roles_ordered = sorted(
            base_roles,
            key=lambda r: (
                ROLE_PREFERRED_ORDER.index(r)
                if r in ROLE_PREFERRED_ORDER
                else len(ROLE_PREFERRED_ORDER)
            ),
        )

        # --- строки по видам работ ---
        # Вид, уменьшающий запас, — сумма по людям роли: у кого свои проценты —
        # по ним, у остальных — по правилу роли (``pct_by_role`` — правило роли).
        # Внешний QA и виды, не уменьшающие запас, — по правилу роли для всех.
        rule_gross_by_role: dict[str, float] = {}
        own_by_role: dict[str, list[str]] = {}
        for emp_id, gross in gross_by_emp.items():
            role = emp_role[emp_id]
            if not role:
                continue
            if emp_id in personal_normed:
                own_by_role.setdefault(role, []).append(emp_id)
            else:
                rule_gross_by_role[role] = rule_gross_by_role.get(role, 0.0) + gross

        wt_rows: list[WorkTypeSummaryRow] = []
        for wt in work_types:
            hours_by_role: dict[str, float] = {}
            pct_by_role: dict[str, Optional[float]] = {}
            total_wt = 0.0
            for role in roles_ordered:
                pct = wt_pct_for_role(wt.id, role)
                pct_by_role[role] = pct
                if wt.subtracts_from_pool and not (
                    role == "qa" and ext_qa is not None
                ):
                    raw = rule_gross_by_role.get(role, 0.0) * (pct or 0.0) / 100.0 + sum(
                        gross_by_emp[emp_id] * personal_normed[emp_id].get(wt.id, 0.0) / 100.0
                        for emp_id in own_by_role.get(role, [])
                    )
                else:
                    raw = gross_by_role.get(role, 0.0) * (pct or 0.0) / 100.0
                h = round(raw, 2)
                hours_by_role[role] = h
                total_wt += h
            if total_wt > 0 or any(v is not None for v in pct_by_role.values()):
                wt_rows.append(
                    WorkTypeSummaryRow(
                        work_type_id=wt.id,
                        work_type_label=wt.label,
                        hours_by_role=hours_by_role,
                        pct_by_role=pct_by_role,
                        total_hours=round(total_wt, 2),
                        subtracts_from_pool=wt.subtracts_from_pool,
                    )
                )

        # --- брони других команд по ролям ---
        def _by_role(hours_by_emp: dict[str, float]) -> dict[str, float]:
            # Внешний QA замещает штатных тестировщиков — их брони не в счёт.
            per_role: dict[str, float] = {}
            for emp_id, h in hours_by_emp.items():
                role = emp_role[emp_id]
                if not role or h <= 0:
                    continue
                if role == "qa" and ext_qa is not None:
                    continue
                per_role[role] = round(per_role.get(role, 0.0) + h, 2)
            return per_role

        booked_by_role = _by_role(booked_by_emp)
        lent_by_role = _by_role(lent_by_emp)
        primary_normed_by_role = _by_role(primary_normed_by_emp)

        # --- доступные часы = валовые − обязательные (только subtracts_from_pool=True)
        #     − брони других команд ---
        available_by_role: dict[str, float] = {}
        # До вычета броней — для разреза по группам.
        net_by_role: dict[str, float] = {}
        for role in roles_ordered:
            gross = gross_by_role.get(role, 0.0)
            # Внешний QA — это уже «чистые» часы подрядчика на квартал, заданные
            # вручную командой. Обязательные работы (совещания и т.п.) к ним не
            # применяются: команда сама закладывает нужное число. Иначе введённое
            # значение урезалось на % обязательных работ (визуально «делилось»).
            if role == "qa" and ext_qa is not None:
                available_by_role[role] = round(gross, 2)
                continue
            mandatory_total = sum(
                row.hours_by_role.get(role, 0.0)
                for row in wt_rows
                if row.subtracts_from_pool
            )
            net_by_role[role] = round(max(0.0, gross - mandatory_total), 2)
            available_by_role[role] = round(
                max(
                    0.0,
                    gross - mandatory_total - booked_by_role.get(role, 0.0)
                    - primary_normed_by_role.get(role, 0.0),
                ),
                2,
            )

        gross_total = round(sum(gross_by_role.values()), 2)
        available_total = round(sum(available_by_role.values()), 2)

        # --- разрез по группам внутри команды ---
        # Часы человека делятся по дням: каждый день — по его доле в группах
        # в этот день (ключ "" — день без группы), поэтому сумма по группам
        # сходится с итогом по команде по построению. Часы после обязательных
        # работ роли делятся между группами по тем же часам людей (у кого
        # свои проценты — по ним): доля группы — её часы после обязательных
        # работ к таким же часам роли. Брони других команд — не процент: они
        # снимаются с групп того, кого забронировали, по его доле в дни брони.
        subgroups = [{"id": g, "name": n} for g, n in groups]
        gross_by_subgroup_role: dict[str, dict[str, float]] = {}
        available_by_subgroup_role: dict[str, dict[str, float]] = {}
        if subgroups:
            sub_wts = [wt for wt in work_types if wt.subtracts_from_pool]

            def emp_net(emp_id: str) -> float:
                """Часы сотрудника после обязательных работ (до броней)."""
                own = personal_normed.get(emp_id)
                pct = sum(
                    own.get(wt.id, 0.0)
                    if own is not None
                    else (wt_pct_for_role(wt.id, emp_role[emp_id]) or 0.0)
                    for wt in sub_wts
                )
                return max(0.0, gross_by_emp[emp_id] * (1.0 - pct / 100.0))

            booked_by_subgroup_role: dict[str, dict[str, float]] = {}
            net_by_subgroup_role: dict[str, dict[str, float]] = {}
            net_people_by_role: dict[str, float] = {}
            for emp_id, per_group in gross_by_emp_group.items():
                role = emp_role[emp_id]
                if not role:
                    continue
                # Внешний QA задан вручную на всю команду и группе не принадлежит.
                if role == "qa" and ext_qa is not None:
                    continue
                emp_gross = gross_by_emp[emp_id]
                emp_taken = booked_by_emp_group[emp_id]
                net_total = emp_net(emp_id)
                for sg_key, hours in per_group.items():
                    bucket = gross_by_subgroup_role.setdefault(sg_key, {})
                    bucket[role] = round(bucket.get(role, 0.0) + hours, 2)
                    taken_bucket = booked_by_subgroup_role.setdefault(sg_key, {})
                    taken_bucket[role] = taken_bucket.get(role, 0.0) + emp_taken.get(sg_key, 0.0)
                    net = net_total * (hours / emp_gross) if emp_gross else 0.0
                    net_bucket = net_by_subgroup_role.setdefault(sg_key, {})
                    net_bucket[role] = net_bucket.get(role, 0.0) + net
                    net_people_by_role[role] = net_people_by_role.get(role, 0.0) + net

            for sg_key, roles in gross_by_subgroup_role.items():
                out: dict[str, float] = {}
                for role in roles:
                    team_net = net_people_by_role.get(role, 0.0)
                    share = net_by_subgroup_role[sg_key][role] / team_net if team_net else 0.0
                    taken = booked_by_subgroup_role.get(sg_key, {}).get(role, 0.0)
                    out[role] = round(
                        max(0.0, net_by_role.get(role, 0.0) * share - taken), 2
                    )
                available_by_subgroup_role[sg_key] = out

        ungrouped_employees = sorted(
            (
                {"employee_id": emp_id, "display_name": emp_name.get(emp_id, emp_id)}
                for emp_id in ss.ungrouped_members(self.db, team, period_start, last_day)
            ),
            key=lambda e: (e["display_name"], e["employee_id"]),
        )

        return ResourceSummary(
            year=year,
            quarter=q,
            team=team,
            roles=list(roles_ordered),
            role_employee_names=role_employee_names,
            gross_by_role=gross_by_role,
            gross_total=gross_total,
            work_type_rows=wt_rows,
            available_by_role=available_by_role,
            available_total=available_total,
            external_qa_hours=ext_qa,
            calendar_gross_by_role=calendar_gross_by_role,
            absence_days_by_employee=absence_days_by_employee,
            subgroups=subgroups,
            gross_by_subgroup_role=gross_by_subgroup_role,
            available_by_subgroup_role=available_by_subgroup_role,
            booked_by_other_teams_by_role=booked_by_role,
            borrowed_by_other_teams_by_role=lent_by_role,
            ungrouped_employees=ungrouped_employees,
            primary_normed_by_role=primary_normed_by_role,
            primary_normed_people=sorted(
                (
                    {"employee_id": eid, "display_name": emp_name[eid], "hours": h}
                    for eid, h in primary_normed_by_emp.items()
                    if h > 0
                ),
                key=lambda x: x["display_name"],
            ),
            qa_counted=qa_on,
        )
