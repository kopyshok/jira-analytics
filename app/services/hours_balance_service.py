"""Сервис расчёта баланса часов: переработки и автоотгулы.

Норма дня = производственный календарь − официальные отсутствия (кроме «Отгула»).
Дельта дня = факт − эффективная норма. Накопительный баланс по периоду.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional
import logging

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.models.absence import Absence
from app.models.absence_reason import AbsenceReason
from app.models.employee import Employee
from app.models.employee_team import EmployeeTeam
from app.models.hours_balance_adjustment import HoursBalancePaidDay, HoursBalanceReset
from app.models.issue import Issue
from app.models.worklog import Worklog
from app.services import mgmt_hours
from app.services import team_membership as tm
from app.services.production_calendar_service import ProductionCalendarService

logger = logging.getLogger(__name__)

DAY_OFF_CODE = "day_off"
CLASS_THRESHOLD_PCT = 0.10  # ±10% от нормы — считается «норма»
# Баланс не обнуляется в новый год: копится с этой даты, пока сотруднику не
# поставят сброс (HoursBalanceReset). До отмены новогоднего обнуления счёт шёл
# с 1 января 2026 — с него и продолжается.
# ponytail: одна дата на сервис; своя дата у сотрудника или команды — сбросом.
DEFAULT_BALANCE_START = date(2026, 1, 1)

MONTH_LABELS_RU = [
    "Янв", "Фев", "Мар", "Апр", "Май", "Июн",
    "Июл", "Авг", "Сен", "Окт", "Ноя", "Дек",
]


@dataclass
class DayCalc:
    day: date
    norm: float
    fact: float
    delta: float
    kind: str  # norm | overtime | paid | skip | absence | holiday
    absence_label: Optional[str] = None
    paid_hours: float = 0.0  # оплаченная переработка дня: в delta и баланс не входит
    paid_by: Optional[str] = None
    paid_at: Optional[datetime] = None
    # Переработка дня без разнесённых часов управления (и без оплаченной):
    # delta может быть больше — часы управления в баланс идут, в переработку нет.
    overtime_hours: float = 0.0


@dataclass
class EmployeeBalanceResult:
    id: str
    full_name: str
    role_label: Optional[str]
    avatar_url: Optional[str]
    initials: str
    balance_hours: float
    overtime_days: int
    overtime_hours: float
    skip_days: int
    skip_hours: float
    sparkline: list
    left_at: Optional[date] = None
    paid_days: int = 0
    paid_hours: float = 0.0
    reset_date: Optional[date] = None


@dataclass
class TeamBalanceResult:
    period_from: date
    period_to: date
    working_days: int
    team_summary_employees_count: int
    team_summary_overtime_hours: float
    team_summary_skip_hours: float
    team_summary_net_balance: float
    employees: list
    team_summary_paid_hours: float = 0.0


@dataclass
class MonthlySummaryResult:
    year: int
    month: int
    label: str
    balance: float
    overtime_days: int
    skip_days: int


@dataclass
class EmployeeDetailResult:
    employee_id: str
    full_name: str
    role_label: Optional[str]
    team_label: Optional[str]
    initials: str
    avatar_url: Optional[str]
    period_from: date
    period_to: date
    balance_hours: float
    overtime_days: int
    overtime_hours: float
    skip_days: int
    skip_hours: float
    monthly: list
    days: list
    paid_days: int = 0
    paid_hours: float = 0.0
    reset_date: Optional[date] = None
    reset_by: Optional[str] = None
    reset_at: Optional[datetime] = None


class HoursBalanceService:
    def __init__(
        self,
        db: Session,
        production_calendar: Optional[ProductionCalendarService] = None,
    ) -> None:
        self.db = db
        self.production_calendar = production_calendar or ProductionCalendarService(db)
        self._warn_if_day_off_missing()

    def subtract_workdays(self, end: date, n: int) -> date:
        """Сдвинуть дату назад на ``n`` рабочих дней (без учёта самого ``end``).

        Используется виджетом баланса часов: при настройке «лаг N рабочих дней»
        правая граница окна = ``today − N рабочих дней``. Выходные и праздники
        пропускаются согласно ``production_calendar_day``; без записи — fallback
        Пн–Пт. При ``n <= 0`` возвращается исходный ``end``.
        """
        if n <= 0:
            return end
        cur = end
        shift = 0
        # Защита от бесконечного цикла на случай аномального production calendar
        for _ in range(n * 7 + 30):
            cur -= timedelta(days=1)
            if self.production_calendar.is_workday(cur):
                shift += 1
                if shift >= n:
                    return cur
        return cur

    def _warn_if_day_off_missing(self) -> None:
        exists = (
            self.db.query(AbsenceReason)
            .filter(AbsenceReason.code == DAY_OFF_CODE)
            .first()
        )
        if exists is None:
            logger.warning(
                "AbsenceReason code='%s' not found — автоотгулы детектиться не будут.",
                DAY_OFF_CODE,
            )

    def _absence_map(
        self,
        employee_ids: list[str],
        from_: date,
        to_: date,
    ) -> dict[tuple[str, date], str]:
        """Карта (employee_id, day) -> reason_label для absences кроме day_off."""
        if not employee_ids:
            return {}
        rows = (
            self.db.query(Absence, AbsenceReason)
            .join(AbsenceReason, Absence.reason_id == AbsenceReason.id)
            .filter(
                Absence.employee_id.in_(employee_ids),
                Absence.end_date >= from_,
                Absence.start_date <= to_,
                AbsenceReason.code != DAY_OFF_CODE,
            )
            .all()
        )
        result: dict[tuple[str, date], str] = {}
        for absence, reason in rows:
            cur = max(absence.start_date, from_)
            end = min(absence.end_date, to_)
            while cur <= end:
                result[(absence.employee_id, cur)] = reason.label
                cur += timedelta(days=1)
        return result

    def _worklog_maps(
        self,
        employee_ids: list[str],
        from_: date,
        to_: date,
    ) -> tuple[dict[tuple[str, date], float], dict[tuple[str, date], float]]:
        """Две карты (employee_id, day) -> часы: всё списанное и из него часы управления.

        Разнесённые часы управления отработаны и в баланс идут, но переработкой
        не считаются: в конце месяца их разносят записями по всем дням, и день
        «выше нормы» из-за них — не переработка. Правило — общее
        (``mgmt_hours``); выключено — вторая карта пуста. Запрос один: второй
        проход по списаниям стоит столько же, сколько первый.
        """
        if not employee_ids:
            return {}, {}
        from app.models.worklog import Worklog as W
        day_col = func.date(W.started_at).label("day")
        cols = [W.employee_id, day_col, func.sum(W.hours).label("hours")]
        if mgmt_hours.read_rule(self.db).enabled:
            cols.append(func.sum(case((mgmt_hours.is_mgmt(self.db, W), W.hours), else_=0.0)))
        rows = (
            self.db.query(*cols)
            .filter(
                W.employee_id.in_(employee_ids),
                W.started_at >= from_,
                W.started_at < to_ + timedelta(days=1),
            )
            .group_by(W.employee_id, day_col)
            .all()
        )
        result: dict[tuple[str, date], float] = {}
        mgmt: dict[tuple[str, date], float] = {}
        for emp_id, day_val, hours, *mgmt_sum in rows:
            # SQLite func.date returns string; coerce
            if isinstance(day_val, str):
                day_val = date.fromisoformat(day_val)
            result[(emp_id, day_val)] = float(hours or 0)
            if mgmt_sum and mgmt_sum[0]:
                mgmt[(emp_id, day_val)] = float(mgmt_sum[0])
        return result, mgmt

    def _resets(self, employee_ids: list[str]) -> dict[str, HoursBalanceReset]:
        """Сбросы отклонений: employee_id -> запись с датой начала счёта."""
        if not employee_ids:
            return {}
        rows = (
            self.db.query(HoursBalanceReset)
            .filter(HoursBalanceReset.employee_id.in_(employee_ids))
            .all()
        )
        return {r.employee_id: r for r in rows}

    def _paid(
        self, employee_ids: list[str], from_: date, to_: date
    ) -> dict[tuple[str, date], HoursBalancePaidDay]:
        """Оплаченные дни: (employee_id, day) -> отметка."""
        if not employee_ids:
            return {}
        rows = (
            self.db.query(HoursBalancePaidDay)
            .filter(
                HoursBalancePaidDay.employee_id.in_(employee_ids),
                HoursBalancePaidDay.day >= from_,
                HoursBalancePaidDay.day <= to_,
            )
            .all()
        )
        return {(r.employee_id, r.day): r for r in rows}

    def own_starts(self, employee_ids: list[str], from_: date) -> dict[str, date]:
        """С какой даты у каждого идёт счёт: начало окна или дата его сброса."""
        resets = self._resets(employee_ids)
        return {
            e: max(from_, resets[e].reset_date) if e in resets else from_
            for e in employee_ids
        }

    def set_reset(
        self, employee_ids: list[str], reset_date: Optional[date], by: Optional[str]
    ) -> int:
        """Поставить сотрудникам сброс отклонений до даты; без даты — убрать.

        Незнакомые id пропускаются. Возвращает число затронутых сотрудников.
        """
        known = [
            row[0]
            for row in self.db.query(Employee.id).filter(Employee.id.in_(set(employee_ids)))
        ] if employee_ids else []
        existing = self._resets(known)
        for emp_id in known:
            row = existing.get(emp_id)
            if reset_date is None:
                if row is not None:
                    self.db.delete(row)
            elif row is None:
                self.db.add(HoursBalanceReset(
                    employee_id=emp_id, reset_date=reset_date, set_by_name=by,
                ))
            else:
                row.reset_date = reset_date
                row.set_by_name = by
        self.db.commit()
        return len(known)

    def set_paid(self, employee_id: str, day: date, paid: bool, by: Optional[str]) -> None:
        """Отметить переработку дня оплаченной или снять отметку."""
        row = (
            self.db.query(HoursBalancePaidDay)
            .filter(
                HoursBalancePaidDay.employee_id == employee_id,
                HoursBalancePaidDay.day == day,
            )
            .first()
        )
        if paid and row is None:
            self.db.add(HoursBalancePaidDay(employee_id=employee_id, day=day, set_by_name=by))
        elif not paid and row is not None:
            self.db.delete(row)
        self.db.commit()

    def membership_windows(
        self,
        teams_filter: list[str] | None,
        from_: date,
        to_: date,
    ) -> dict[str, list[tuple[date, date]]] | None:
        """Отрезки участия в выбранных командах внутри окна.

        ``None`` — фильтра команд нет, резать нечего. Иначе словарь
        ``employee_id -> [(с, по), ...]``; отсутствие ключа означает «в этих
        командах в окне не состоял» — все дни такого сотрудника пропускаются.
        """
        if not teams_filter:
            return None
        return tm.member_intervals(self.db, teams_filter, from_, to_)

    def team_start(
        self,
        employee_id: str,
        teams_filter: list[str] | None,
        period_from: date,
    ) -> date:
        """Эффективная дата старта сотрудника в выбранных командах.

        1) Минимальный joined_at среди membership в teams_filter (или всех если фильтр пуст);
        2) Если нет — первый worklog на задачах с Issue.team в teams_filter;
        3) Иначе — period_from.

        Результат — max(period_from, найденная_дата).
        """
        return self.team_starts([employee_id], teams_filter, period_from)[employee_id]

    def team_starts(
        self,
        employee_ids: list[str],
        teams_filter: list[str] | None,
        period_from: date,
    ) -> dict[str, date]:
        """``team_start`` для пачки сотрудников: два запроса на всех, а не на каждого."""
        if not employee_ids:
            return {}
        q = self.db.query(EmployeeTeam.employee_id, func.min(EmployeeTeam.joined_at)).filter(
            EmployeeTeam.employee_id.in_(employee_ids),
            EmployeeTeam.joined_at.is_not(None),
            # Периоды, закончившиеся до начала окна, дату старта не задают.
            or_(EmployeeTeam.left_at.is_(None), EmployeeTeam.left_at > period_from),
        )
        if teams_filter:
            q = q.filter(EmployeeTeam.team.in_(teams_filter))
        found: dict[str, date | datetime | None] = {
            emp_id: d for emp_id, d in q.group_by(EmployeeTeam.employee_id).all()
        }

        # Fallback β: first worklog on Issue.team in filter
        rest = [e for e in employee_ids if e not in found]
        if rest:
            q2 = (
                self.db.query(Worklog.employee_id, func.min(Worklog.started_at))
                .join(Issue, Worklog.issue_id == Issue.id)
                .filter(Worklog.employee_id.in_(rest))
            )
            if teams_filter:
                q2 = q2.filter(Issue.team.in_(teams_filter))
            found.update((emp_id, d) for emp_id, d in q2.group_by(Worklog.employee_id).all())

        result: dict[str, date] = {}
        for emp_id in employee_ids:
            d = found.get(emp_id)
            if isinstance(d, datetime):
                d = d.date()
            result[emp_id] = max(period_from, d) if d else period_from
        return result

    def compute_team(
        self,
        employee_ids: list,
        from_: date,
        to_: date,
        teams_filter: list[str] | None = None,
    ) -> TeamBalanceResult:
        """Считает баланс часов по команде за период."""
        if not employee_ids:
            return TeamBalanceResult(
                period_from=from_,
                period_to=to_,
                working_days=0,
                team_summary_employees_count=0,
                team_summary_overtime_hours=0.0,
                team_summary_skip_hours=0.0,
                team_summary_net_balance=0.0,
                employees=[],
            )

        employees = (
            self.db.query(Employee)
            .filter(Employee.id.in_(employee_ids))
            .all()
        )
        if not employees:
            return TeamBalanceResult(
                period_from=from_,
                period_to=to_,
                working_days=0,
                team_summary_employees_count=0,
                team_summary_overtime_hours=0.0,
                team_summary_skip_hours=0.0,
                team_summary_net_balance=0.0,
                employees=[],
            )

        # Окно начинается с самой ранней даты, с которой хоть у кого-то идёт
        # счёт: сброшены все показанные — дни до сброса не листаем вовсе.
        resets = self._resets([e.id for e in employees])
        own_from = {
            e.id: max(from_, resets[e.id].reset_date) if e.id in resets else from_
            for e in employees
        }
        from_ = min(own_from.values())
        paid = self._paid(employee_ids, from_, to_)

        cal_hours = self.production_calendar.hours_in_range_map(from_, to_)
        absences = self._absence_map(employee_ids, from_, to_)
        worklogs, mgmt = self._worklog_maps(employee_ids, from_, to_)

        # Build list of working days + ALL days that have worklog activity
        working_days = 0
        days_iter: list[date] = []
        logged_days = {d for (_, d), h in worklogs.items() if h > 0}
        cur = from_
        while cur <= to_:
            ch = cal_hours.get(cur)
            if ch is not None:
                is_workday = ch > 0
            else:
                is_workday = cur.weekday() < 5
            if is_workday:
                working_days += 1
                days_iter.append(cur)
            elif cur in logged_days:
                # Include weekend/holiday days only if someone logged work there
                days_iter.append(cur)
            cur += timedelta(days=1)
        # Deduplicate and sort
        days_iter = sorted(set(days_iter))

        windows = self.membership_windows(teams_filter, from_, to_)
        # Старт в командах ищем от собственного начала счёта сотрудника — так же,
        # как календарь сотрудника: иначе карточка и календарь расходятся, когда
        # сброс попал в перерыв между периодами участия.
        starts: dict[str, date] = {}
        for start in set(own_from.values()):
            ids = [emp_id for emp_id, s in own_from.items() if s == start]
            starts.update(self.team_starts(ids, teams_filter, start))

        emp_results: list[EmployeeBalanceResult] = []
        team_overtime = 0.0
        team_skip = 0.0
        team_paid = 0.0
        for e in employees:
            emp_id = e.id  # атрибут ORM дорог в цикле по дням × сотрудникам
            intervals = None if windows is None else windows.get(emp_id, [])
            balance = 0.0
            overtime_days = 0
            overtime_hours = 0.0
            skip_days = 0
            skip_hours = 0.0
            sparkline: list[float] = []
            paid_days = 0
            paid_hours = 0.0
            eff_from = starts[emp_id]  # уже не раньше даты сброса
            reset = resets.get(emp_id)
            for d in days_iter:
                # Дни вне участия в выбранных командах — не наши: до вступления,
                # после выбытия/перевода. Нулевая точка в спарклайне.
                if d < eff_from or (
                    intervals is not None and not tm.day_in_intervals(d, intervals)
                ):
                    sparkline.append(balance)
                    continue
                ch = cal_hours.get(d)
                if ch is not None:
                    base_norm = ch
                else:
                    base_norm = 8.0 if d.weekday() < 5 else 0.0
                absence_label = absences.get((emp_id, d))
                # Официальное отсутствие (кроме day_off) обнуляет норму.
                # Если сотрудник всё равно работал в отпуск/больничный — это
                # переработка (norm=0, fact>0 → +fact).
                norm_eff = 0.0 if absence_label else max(0.0, base_norm)
                fact = worklogs.get((emp_id, d), 0.0)
                if norm_eff == 0 and fact == 0:
                    sparkline.append(balance)
                    continue
                delta = fact - norm_eff
                # Переработка — превышение нормы без разнесённых часов управления.
                over = max(0.0, delta - mgmt.get((emp_id, d), 0.0)) if delta > 0 else 0.0
                if over > 0 and (emp_id, d) in paid:
                    # Оплаченная переработка: в баланс и счётчики не идёт.
                    paid_days += 1
                    paid_hours += over
                    delta -= over
                    over = 0.0
                balance += delta
                if over > 0 and (norm_eff == 0 or over > norm_eff * CLASS_THRESHOLD_PCT):
                    overtime_days += 1
                    overtime_hours += over
                elif delta < 0 and abs(delta) > norm_eff * CLASS_THRESHOLD_PCT:
                    skip_days += 1
                    skip_hours += delta  # negative
                sparkline.append(balance)

            # Выбыл, если последний день участия внутри окна — не последний
            # день окна. Уход после окна не помечаем: это ещё не случилось.
            left_at = None
            if intervals and intervals[-1][1] < to_:
                left_at = intervals[-1][1] + timedelta(days=1)

            initials = "".join(p[0] for p in e.display_name.split()[:2]).upper() if e.display_name else "?"
            emp_results.append(EmployeeBalanceResult(
                id=emp_id,
                full_name=e.display_name,
                role_label=getattr(getattr(e, "role", None), "label", None),
                avatar_url=getattr(e, "avatar_url", None),
                initials=initials,
                balance_hours=round(balance, 1),
                overtime_days=overtime_days,
                overtime_hours=round(overtime_hours, 1),
                skip_days=skip_days,
                skip_hours=round(skip_hours, 1),
                sparkline=[round(v, 1) for v in sparkline],
                left_at=left_at,
                paid_days=paid_days,
                paid_hours=round(paid_hours, 1),
                reset_date=reset.reset_date if reset is not None else None,
            ))
            team_overtime += overtime_hours
            team_skip += skip_hours
            team_paid += paid_hours

        # Нетто-баланс команды = сумма индивидуальных балансов сотрудников.
        # team_overtime / team_skip считают только дни с переработкой/отгулом
        # (за порогом ±10%), но balance включает ВСЕ дни (в т.ч. дрейф на
        # нормированных) — поэтому overtime+skip ≠ нетто.
        team_balance = sum(r.balance_hours for r in emp_results)
        return TeamBalanceResult(
            period_from=from_,
            period_to=to_,
            working_days=working_days,
            team_summary_employees_count=len(emp_results),
            team_summary_overtime_hours=round(team_overtime, 1),
            team_summary_skip_hours=round(team_skip, 1),
            team_summary_net_balance=round(team_balance, 1),
            employees=emp_results,
            team_summary_paid_hours=round(team_paid, 1),
        )

    def compute_employee(
        self,
        employee_id: str,
        from_: date,
        to_: date,
        teams_filter: list[str] | None = None,
    ) -> EmployeeDetailResult:
        """Посуточный drill-in по одному сотруднику за период."""
        e = self.db.get(Employee, employee_id)
        if e is None:
            raise ValueError(f"Employee {employee_id} not found")

        # Сброс отклонений: счёт и календарь начинаются с его даты.
        reset = self._resets([employee_id]).get(employee_id)
        if reset is not None:
            from_ = max(from_, reset.reset_date)
        paid = self._paid([employee_id], from_, to_)
        paid_days = 0
        paid_hours = 0.0

        cal_hours = self.production_calendar.hours_in_range_map(from_, to_)
        absences = self._absence_map([employee_id], from_, to_)
        worklogs, mgmt = self._worklog_maps([employee_id], from_, to_)

        days: list[DayCalc] = []
        balance = 0.0
        overtime_days = 0
        overtime_hours = 0.0
        skip_days = 0
        skip_hours = 0.0
        monthly_acc: dict[tuple[int, int], dict] = defaultdict(
            lambda: {"balance": 0.0, "overtime_days": 0, "skip_days": 0}
        )
        eff_from = self.team_start(employee_id, teams_filter, from_)
        windows = self.membership_windows(teams_filter, from_, to_)
        intervals = None if windows is None else windows.get(employee_id, [])

        cur = from_
        while cur <= to_:
            # Дни вне участия в выбранных командах — пустые (как выходной)
            if cur < eff_from or (
                intervals is not None and not tm.day_in_intervals(cur, intervals)
            ):
                days.append(DayCalc(cur, 0.0, 0.0, 0.0, "holiday"))
                cur += timedelta(days=1)
                continue
            ch = cal_hours.get(cur)
            if ch is not None:
                base_norm = ch
            else:
                base_norm = 8.0 if cur.weekday() < 5 else 0.0
            absence_label = absences.get((employee_id, cur))
            fact = worklogs.get((employee_id, cur), 0.0)

            paid_row = paid.get((employee_id, cur))
            norm_eff = 0.0 if absence_label else max(0.0, base_norm)
            # Переработка — превышение нормы без разнесённых часов управления:
            # они остаются в delta и балансе, в счётчики переработки не идут.
            over = max(0.0, fact - norm_eff - mgmt.get((employee_id, cur), 0.0))
            if paid_row is not None and over > 0:
                # Оплаченная переработка: день виден, в баланс и счётчики не идёт.
                # Часы управления сверх нормы этого дня в балансе остаются.
                rest = fact - norm_eff - over
                paid_days += 1
                paid_hours += over
                balance += rest
                monthly_acc[(cur.year, cur.month)]["balance"] += rest
                days.append(DayCalc(
                    cur, norm_eff, fact, rest, "paid", absence_label,
                    paid_hours=over,
                    paid_by=paid_row.set_by_name,
                    paid_at=paid_row.created_at,
                ))
                cur += timedelta(days=1)
                continue

            if norm_eff == 0:
                # Отпуск, больничный, выходной: любая работа — сверх нормы.
                if fact > 0:
                    balance += fact
                    monthly_acc[(cur.year, cur.month)]["balance"] += fact
                    kind = "absence" if absence_label else "holiday"
                    if over > 0:
                        kind = "overtime"
                        overtime_days += 1
                        overtime_hours += over
                        monthly_acc[(cur.year, cur.month)]["overtime_days"] += 1
                    days.append(DayCalc(
                        cur, 0.0, fact, fact, kind, absence_label, overtime_hours=over,
                    ))
                elif absence_label:
                    days.append(DayCalc(cur, 0.0, 0.0, 0.0, "absence", absence_label))
                elif paid_row is not None:
                    # Выходной без списаний в календарь не идёт — но с отметкой
                    # «оплачено» идёт, иначе её не снять.
                    days.append(DayCalc(cur, 0.0, 0.0, 0.0, "holiday"))
                cur += timedelta(days=1)
                continue

            # Regular workday — always process (fact=0 → auto-skip detection)
            delta = fact - base_norm
            balance += delta
            month_key = (cur.year, cur.month)
            monthly_acc[month_key]["balance"] += delta
            if over > base_norm * CLASS_THRESHOLD_PCT:
                kind = "overtime"
                overtime_days += 1
                overtime_hours += over
                monthly_acc[month_key]["overtime_days"] += 1
            elif -delta > base_norm * CLASS_THRESHOLD_PCT:
                kind = "skip"
                skip_days += 1
                skip_hours += delta
                monthly_acc[month_key]["skip_days"] += 1
            else:
                kind = "norm"
            days.append(DayCalc(cur, base_norm, fact, delta, kind, overtime_hours=over))
            cur += timedelta(days=1)

        # Отметка «оплачено» на дне без переработки (часы потом поправили):
        # день несёт отметку, чтобы её было видно и можно было снять.
        for dc in days:
            row = paid.get((employee_id, dc.day))
            if row is not None and dc.kind != "paid":
                dc.paid_by, dc.paid_at = row.set_by_name, row.created_at

        monthly = []
        for (y, m), acc in sorted(monthly_acc.items()):
            monthly.append(MonthlySummaryResult(
                year=y,
                month=m,
                label=MONTH_LABELS_RU[m - 1],
                balance=round(acc["balance"], 1),
                overtime_days=acc["overtime_days"],
                skip_days=acc["skip_days"],
            ))

        initials = "".join(p[0] for p in e.display_name.split()[:2]).upper() if e.display_name else "?"
        return EmployeeDetailResult(
            employee_id=e.id,
            full_name=e.display_name,
            role_label=getattr(getattr(e, "role", None), "label", None),
            team_label=getattr(e, "team", None),
            initials=initials,
            avatar_url=getattr(e, "avatar_url", None),
            period_from=from_,
            period_to=to_,
            balance_hours=round(balance, 1),
            overtime_days=overtime_days,
            overtime_hours=round(overtime_hours, 1),
            skip_days=skip_days,
            skip_hours=round(skip_hours, 1),
            monthly=monthly,
            days=days,
            paid_days=paid_days,
            paid_hours=round(paid_hours, 1),
            reset_date=reset.reset_date if reset is not None else None,
            reset_by=reset.set_by_name if reset is not None else None,
            reset_at=reset.updated_at if reset is not None else None,
        )
