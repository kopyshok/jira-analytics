"""Баланс часов: разнесённые часы управления — не переработка, но в балансе остаются."""

from datetime import date, datetime
from itertools import count

import pytest

from app.models import AppSetting, Employee, Issue, Project, Worklog
from app.services import mgmt_hours
from app.services.hours_balance_service import HoursBalanceService

FROM = date(2026, 1, 12)  # понедельник
TO = date(2026, 1, 30)  # пятница; праздников в окне нет
DAY = date(2026, 1, 14)  # среда
SATURDAY = date(2026, 1, 17)
PHRASE = "распределение управленческих часов"
_ids = count()


def set_rule(db, start="2026-01-01", phrase=PHRASE):
    for key, value in ((mgmt_hours.KEY_FROM, start), (mgmt_hours.KEY_PHRASE, phrase)):
        row = db.query(AppSetting).filter_by(key=key).one_or_none() or AppSetting(key=key)
        row.value = value
        db.add(row)
    db.commit()


def log(db, day: date, hours: float, mgmt: bool = False) -> None:
    """Списание: обычное — в задачу, управленческое — на эпик с фразой в комментарии."""
    n = next(_ids)
    db.add(Worklog(
        id=f"wl-{n}", jira_worklog_id=f"j-{n}", employee_id="emp-1",
        issue_id="epic" if mgmt else "task",
        hours=hours, time_spent_seconds=int(hours * 3600),
        started_at=datetime(day.year, day.month, day.day, 10, 0),
        comment_text=f"12.2026: {PHRASE}" if mgmt else None,
    ))


@pytest.fixture
def db(db_session):
    """Сотрудник с ровной нормой во все будни окна, кроме DAY; правило включено."""
    db_session.add(Project(id="proj", jira_project_id="JP", key="P", name="P"))
    for key, kind in (("epic", "Эпик"), ("task", "Task")):
        db_session.add(Issue(
            id=key, jira_issue_id=key, key=f"P-{key}", summary=key,
            issue_type=kind, status="Open", project_id="proj",
        ))
    db_session.add(Employee(id="emp-1", jira_account_id="jira-1", display_name="Тестов 1", is_active=True))
    for n in range(FROM.day, TO.day + 1):
        d = date(2026, 1, n)
        if d.weekday() < 5 and d != DAY:
            log(db_session, d, 8.0)
    set_rule(db_session)
    return db_session


def results(db):
    """Карточка в виджете команды, итог команды и календарь сотрудника."""
    svc = HoursBalanceService(db)
    team = svc.compute_team(["emp-1"], FROM, TO)
    detail = svc.compute_employee("emp-1", FROM, TO)
    return team, team.employees[0], detail, {d.day: d for d in detail.days}


def test_plain_overtime_counts_as_before(db):
    """Обычный день: переработка без часов управления считается как раньше."""
    log(db, DAY, 11.0)
    db.commit()
    team, card, detail, days = results(db)
    assert (card.overtime_days, card.overtime_hours, card.balance_hours) == (1, 3.0, 3.0)
    assert team.team_summary_overtime_hours == 3.0
    assert (detail.overtime_days, detail.overtime_hours, detail.balance_hours) == (1, 3.0, 3.0)
    assert (days[DAY].kind, days[DAY].delta, days[DAY].overtime_hours) == ("overtime", 3.0, 3.0)


def test_mgmt_only_excess_is_not_overtime(db):
    """Сверх нормы только часы управления: день обычный, часы в балансе остаются."""
    log(db, DAY, 8.0)
    log(db, DAY, 4.0, mgmt=True)
    db.commit()
    team, card, detail, days = results(db)
    assert (card.overtime_days, card.overtime_hours, card.balance_hours) == (0, 0.0, 4.0)
    assert (team.team_summary_overtime_hours, team.team_summary_net_balance) == (0.0, 4.0)
    assert card.sparkline[-1] == 4.0
    assert (detail.overtime_days, detail.overtime_hours, detail.balance_hours) == (0, 0.0, 4.0)
    assert (days[DAY].kind, days[DAY].delta, days[DAY].overtime_hours) == ("norm", 4.0, 0.0)
    assert (detail.monthly[0].overtime_days, detail.monthly[0].balance) == (0, 4.0)


def test_mixed_day_counts_only_real_part(db):
    """Смешанный день: переработка — только работа сверх нормы без часов управления."""
    log(db, DAY, 10.0)
    log(db, DAY, 3.0, mgmt=True)
    db.commit()
    team, card, detail, days = results(db)
    assert (card.overtime_days, card.overtime_hours, card.balance_hours) == (1, 2.0, 5.0)
    assert team.team_summary_overtime_hours == 2.0
    assert (detail.overtime_days, detail.overtime_hours, detail.balance_hours) == (1, 2.0, 5.0)
    assert (days[DAY].kind, days[DAY].delta, days[DAY].overtime_hours) == ("overtime", 5.0, 2.0)
    assert detail.monthly[0].overtime_days == 1


@pytest.mark.parametrize("rule", [("", ""), None])
def test_rule_off_keeps_old_behaviour(db, rule):
    """Правило выключено (оба условия пустые или настроек нет): всё как до правки."""
    if rule is None:
        db.query(AppSetting).filter(AppSetting.key.in_(mgmt_hours.SETTING_KEYS)).delete()
        db.commit()
    else:
        set_rule(db, *rule)
    log(db, DAY, 10.0)
    log(db, DAY, 3.0, mgmt=True)
    db.commit()
    team, card, detail, days = results(db)
    assert (card.overtime_days, card.overtime_hours, card.balance_hours) == (1, 5.0, 5.0)
    assert (detail.overtime_days, detail.overtime_hours) == (1, 5.0)
    assert (days[DAY].kind, days[DAY].overtime_hours) == ("overtime", 5.0)


def test_rule_start_date_is_respected(db):
    """Такое же списание раньше даты правила — обычная работа, значит переработка."""
    set_rule(db, start="2026-01-20")
    log(db, DAY, 8.0)
    log(db, DAY, 4.0, mgmt=True)
    db.commit()
    assert results(db)[1].overtime_hours == 4.0


def test_mgmt_hours_still_close_underwork(db):
    """Часы управления закрывают недобор дня: автоотгула нет, баланс ровный."""
    log(db, DAY, 4.0)
    log(db, DAY, 4.0, mgmt=True)
    db.commit()
    _, card, detail, days = results(db)
    assert (card.skip_days, card.overtime_days, card.balance_hours) == (0, 0, 0.0)
    assert (detail.skip_days, days[DAY].kind) == (0, "norm")


def test_mgmt_on_weekend(db):
    """Выходной: одни часы управления — не переработка; с настоящей работой — только она."""
    log(db, DAY, 8.0)
    log(db, SATURDAY, 5.0, mgmt=True)
    db.commit()
    _, card, detail, days = results(db)
    assert (card.overtime_days, card.balance_hours) == (0, 5.0)
    assert (detail.overtime_days, detail.balance_hours) == (0, 5.0)
    assert (days[SATURDAY].kind, days[SATURDAY].delta) == ("holiday", 5.0)

    log(db, SATURDAY, 2.0)
    db.commit()
    _, card, detail, days = results(db)
    assert (card.overtime_days, card.overtime_hours, card.balance_hours) == (1, 2.0, 7.0)
    assert (detail.overtime_days, detail.overtime_hours) == (1, 2.0)
    assert (days[SATURDAY].kind, days[SATURDAY].overtime_hours) == ("overtime", 2.0)


def test_paid_mark_takes_only_real_overtime(db):
    """«Оплачено» снимает с баланса настоящую переработку; часы управления остаются."""
    log(db, DAY, 10.0)
    log(db, DAY, 3.0, mgmt=True)
    db.commit()
    HoursBalanceService(db).set_paid("emp-1", DAY, True, by="Руководитель")
    team, card, detail, days = results(db)
    assert (card.paid_days, card.paid_hours, card.overtime_days, card.balance_hours) == (1, 2.0, 0, 3.0)
    assert (team.team_summary_paid_hours, team.team_summary_net_balance) == (2.0, 3.0)
    assert (detail.paid_days, detail.paid_hours, detail.balance_hours) == (1, 2.0, 3.0)
    assert (days[DAY].kind, days[DAY].delta, days[DAY].paid_hours) == ("paid", 3.0, 2.0)
    assert detail.monthly[0].balance == 3.0


def test_paid_mark_on_mgmt_only_day_changes_nothing(db):
    """На чисто управленческом дне оплачивать нечего: отметка видна, баланс прежний."""
    log(db, DAY, 8.0)
    log(db, DAY, 4.0, mgmt=True)
    db.commit()
    HoursBalanceService(db).set_paid("emp-1", DAY, True, by="Руководитель")
    _, card, detail, days = results(db)
    assert (card.paid_days, card.balance_hours) == (0, 4.0)
    assert (detail.paid_days, detail.balance_hours) == (0, 4.0)
    assert (days[DAY].kind, days[DAY].paid_by) == ("norm", "Руководитель")


def test_reset_still_cuts_days_before_date(db):
    """Сброс с даты работает как раньше: дни до него не считаются вовсе."""
    log(db, DAY, 10.0)
    log(db, DAY, 3.0, mgmt=True)
    db.commit()
    HoursBalanceService(db).set_reset(["emp-1"], date(2026, 1, 20), by=None)
    _, card, detail, _ = results(db)
    assert (card.overtime_days, card.balance_hours) == (0, 0.0)
    assert (detail.overtime_days, detail.balance_hours) == (0, 0.0)
