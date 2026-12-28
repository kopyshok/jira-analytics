"""Баланс часов: сброс отклонений до даты и оплаченные переработки."""

from datetime import date, datetime

import pytest

from app.models.employee import Employee
from app.models.hours_balance_adjustment import HoursBalancePaidDay, HoursBalanceReset
from app.models.issue import Issue
from app.models.project import Project
from app.models.worklog import Worklog
from app.services.hours_balance_service import HoursBalanceService

FROM = date(2026, 1, 12)  # понедельник
TO = date(2026, 1, 30)  # пятница; праздников в окне нет


@pytest.fixture
def people(db_session):
    db_session.add(Project(id="proj-1", jira_project_id="JP-1", key="P", name="P"))
    db_session.add(Issue(
        id="iss-1", jira_issue_id="JI-1", key="P-1", summary="t",
        issue_type="Task", status="Open", project_id="proj-1",
    ))
    for n in (1, 2):
        db_session.add(Employee(
            id=f"emp-{n}", jira_account_id=f"jira-{n}", display_name=f"Тестов {n}", is_active=True,
        ))
    db_session.commit()


def _log(db, emp_id: str, day: date, hours: float) -> None:
    db.add(Worklog(
        id=f"wl-{emp_id}-{day}", jira_worklog_id=f"j-{emp_id}-{day}", issue_id="iss-1",
        employee_id=emp_id, hours=hours, time_spent_seconds=int(hours * 3600),
        started_at=datetime(day.year, day.month, day.day, 10, 0),
    ))


def _log_workdays(db, emp_id: str, hours: float, first: int = 12, last: int = 30) -> None:
    for n in range(first, last + 1):
        d = date(2026, 1, n)
        if d.weekday() < 5:
            _log(db, emp_id, d, hours)
    db.commit()


def test_reset_drops_overtime_before_date(db_session, people):
    """Сброс с 20 января: переработки 12–19 января в баланс не идут."""
    _log_workdays(db_session, "emp-1", 10.0)
    svc = HoursBalanceService(db_session)
    svc.set_reset(["emp-1"], date(2026, 1, 20), by="Руководитель")

    bal = svc.compute_team(["emp-1"], FROM, TO).employees[0]
    # 20–23 и 26–30 января = 9 рабочих дней × 2 ч
    assert bal.overtime_days == 9
    assert bal.balance_hours == pytest.approx(18.0)
    assert bal.reset_date == date(2026, 1, 20)

    detail = svc.compute_employee("emp-1", FROM, TO)
    assert detail.overtime_days == 9
    assert detail.balance_hours == pytest.approx(18.0)
    assert detail.period_from == date(2026, 1, 20)
    assert detail.days[0].day == date(2026, 1, 20)
    assert detail.reset_date == date(2026, 1, 20)
    assert detail.reset_by == "Руководитель"


def test_reset_drops_underwork_before_date(db_session, people):
    """Сброс убирает и недоработки: пустые дни до даты не дают автоотгулов."""
    _log(db_session, "emp-1", FROM, 8.0)  # счёт идёт с первого списания
    _log_workdays(db_session, "emp-1", 8.0, first=19)
    svc = HoursBalanceService(db_session)
    assert svc.compute_team(["emp-1"], FROM, TO).employees[0].skip_days == 4

    svc.set_reset(["emp-1"], date(2026, 1, 19), by=None)
    bal = svc.compute_team(["emp-1"], FROM, TO).employees[0]
    assert bal.skip_days == 0
    assert bal.balance_hours == pytest.approx(0.0)


def test_team_window_starts_at_common_reset(db_session, people):
    """Сброшены все показанные — окно виджета начинается с даты сброса."""
    svc = HoursBalanceService(db_session)
    svc.set_reset(["emp-1", "emp-2"], date(2026, 1, 20), by=None)
    result = svc.compute_team(["emp-1", "emp-2"], FROM, TO)
    assert result.period_from == date(2026, 1, 20)
    assert result.working_days == 9

    svc.set_reset(["emp-2"], None, by=None)  # у одного сброс убран — окно прежнее
    result = svc.compute_team(["emp-1", "emp-2"], FROM, TO)
    assert result.period_from == FROM
    assert result.working_days == 15


def test_reset_can_be_moved_and_cleared(db_session, people):
    svc = HoursBalanceService(db_session)
    svc.set_reset(["emp-1"], date(2026, 1, 20), by="А")
    svc.set_reset(["emp-1"], date(2026, 1, 14), by="Б")
    row = db_session.query(HoursBalanceReset).one()
    assert (row.reset_date, row.set_by_name) == (date(2026, 1, 14), "Б")

    svc.set_reset(["emp-1"], None, by="Б")
    assert db_session.query(HoursBalanceReset).count() == 0


def test_paid_day_leaves_balance_and_counters(db_session, people):
    """Оплаченная суббота видна в календаре, но в баланс и счётчики не идёт."""
    _log_workdays(db_session, "emp-1", 8.0)
    saturday = date(2026, 1, 17)
    _log(db_session, "emp-1", saturday, 6.0)
    db_session.commit()
    svc = HoursBalanceService(db_session)
    assert svc.compute_team(["emp-1"], FROM, TO).employees[0].balance_hours == pytest.approx(6.0)

    svc.set_paid("emp-1", saturday, True, by="Руководитель")
    result = svc.compute_team(["emp-1"], FROM, TO)
    bal = result.employees[0]
    assert bal.balance_hours == pytest.approx(0.0)
    assert (bal.overtime_days, bal.overtime_hours) == (0, 0.0)
    assert (bal.paid_days, bal.paid_hours) == (1, 6.0)
    assert bal.sparkline[-1] == 0.0
    assert result.team_summary_overtime_hours == 0.0
    assert result.team_summary_paid_hours == 6.0

    detail = svc.compute_employee("emp-1", FROM, TO)
    assert detail.balance_hours == pytest.approx(0.0)
    assert detail.overtime_days == 0
    assert (detail.paid_days, detail.paid_hours) == (1, 6.0)
    day = next(d for d in detail.days if d.day == saturday)
    assert (day.kind, day.delta, day.paid_hours, day.paid_by) == ("paid", 0.0, 6.0, "Руководитель")
    assert detail.monthly[0].balance == pytest.approx(0.0)
    assert detail.monthly[0].overtime_days == 0


def test_paid_workday_overtime_keeps_norm(db_session, people):
    """Оплачена переработка буднего дня: снимается только сверх нормы."""
    _log_workdays(db_session, "emp-1", 8.0)
    day = date(2026, 1, 14)
    db_session.query(Worklog).filter(Worklog.id == f"wl-emp-1-{day}").update({"hours": 11.0})
    db_session.commit()
    svc = HoursBalanceService(db_session)
    svc.set_paid("emp-1", day, True, by=None)

    bal = svc.compute_team(["emp-1"], FROM, TO).employees[0]
    assert bal.balance_hours == pytest.approx(0.0)
    assert (bal.paid_days, bal.paid_hours) == (1, 3.0)


def test_paid_mark_does_not_hide_underwork(db_session, people):
    """Отметка на дне без переработки ничего не прячет: недоработка остаётся."""
    _log_workdays(db_session, "emp-1", 8.0)
    day = date(2026, 1, 14)
    db_session.query(Worklog).filter(Worklog.id == f"wl-emp-1-{day}").update({"hours": 2.0})
    db_session.commit()
    svc = HoursBalanceService(db_session)
    svc.set_paid("emp-1", day, True, by=None)

    bal = svc.compute_team(["emp-1"], FROM, TO).employees[0]
    assert bal.balance_hours == pytest.approx(-6.0)
    assert bal.skip_days == 1
    assert bal.paid_days == 0
    detail_day = next(d for d in svc.compute_employee("emp-1", FROM, TO).days if d.day == day)
    assert detail_day.kind == "skip"


def test_paid_mark_is_idempotent_and_removable(db_session, people):
    svc = HoursBalanceService(db_session)
    day = date(2026, 1, 17)
    svc.set_paid("emp-1", day, True, by="А")
    svc.set_paid("emp-1", day, True, by="Б")
    assert db_session.query(HoursBalancePaidDay).count() == 1

    svc.set_paid("emp-1", day, False, by="Б")
    assert db_session.query(HoursBalancePaidDay).count() == 0


def test_card_and_calendar_agree_when_reset_falls_between_memberships(db_session, people):
    """Сброс попал в перерыв между периодами в командах: карточка и календарь считают одинаково."""
    from app.models.employee_team import EmployeeTeam

    db_session.add_all([
        EmployeeTeam(
            id="et-1", employee_id="emp-1", team="T", is_primary=False,
            joined_at=date(2026, 1, 12), left_at=date(2026, 1, 20),
        ),
        EmployeeTeam(
            id="et-2", employee_id="emp-1", team="T", is_primary=True,
            joined_at=date(2026, 1, 26),
        ),
    ])
    _log_workdays(db_session, "emp-1", 8.0, first=26)
    svc = HoursBalanceService(db_session)
    svc.set_reset(["emp-1"], date(2026, 1, 21), by=None)

    # emp-2 без сброса держит общее окно с 12 января
    card = next(e for e in svc.compute_team(["emp-1", "emp-2"], FROM, TO).employees if e.id == "emp-1")
    detail = svc.compute_employee("emp-1", FROM, TO)
    # 21–23 января сотрудник ни в одной команде не состоял — автоотгулов нет
    assert (card.skip_days, card.balance_hours) == (0, pytest.approx(0.0))
    assert (detail.skip_days, detail.balance_hours) == (card.skip_days, pytest.approx(card.balance_hours))


def test_paid_mark_without_overtime_stays_visible(db_session, people):
    """Часы поправили после отметки: переработки нет, но отметка видна — её можно снять."""
    _log_workdays(db_session, "emp-1", 8.0)
    svc = HoursBalanceService(db_session)
    workday, saturday = date(2026, 1, 14), date(2026, 1, 17)
    svc.set_paid("emp-1", workday, True, by="Руководитель")
    svc.set_paid("emp-1", saturday, True, by="Руководитель")

    detail = svc.compute_employee("emp-1", FROM, TO)
    assert (detail.paid_days, detail.balance_hours) == (0, pytest.approx(0.0))
    by_day = {d.day: d for d in detail.days}
    assert (by_day[workday].kind, by_day[workday].paid_by) == ("norm", "Руководитель")
    assert by_day[workday].paid_at is not None
    # суббота без списаний в календарь обычно не попадает — с отметкой попадает
    assert (by_day[saturday].kind, by_day[saturday].paid_by) == ("holiday", "Руководитель")
    assert [d.day for d in detail.days] == sorted(d.day for d in detail.days)
