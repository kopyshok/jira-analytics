"""API tests for GET /api/v1/analytics/dashboard/hours-balance (Task 6 + 7)."""
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.database import Base, get_db
from app.models.employee import Employee
from app.models.issue import Issue
from app.models.project import Project
from app.models.worklog import Worklog


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def test_db_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    import app.models  # noqa: F401
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def test_client(test_db_session):
    def _get_db():
        yield test_db_session

    app.dependency_overrides[get_db] = _get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Task 6: summary endpoint
# ---------------------------------------------------------------------------


def test_hours_balance_returns_200_on_empty(test_client):
    """No params, no employees — 200, valid shape, employees: []."""
    r = test_client.get("/api/v1/analytics/dashboard/hours-balance")
    assert r.status_code == 200
    body = r.json()
    assert "period" in body
    assert "team_summary" in body
    assert body["employees"] == []
    # period must have from, to, working_days
    assert "from" in body["period"]
    assert "to" in body["period"]
    assert "working_days" in body["period"]
    # team_summary shape
    ts = body["team_summary"]
    assert ts["employees_count"] == 0
    assert ts["net_balance"] == 0


def test_hours_balance_default_period_from_jan_1(test_client):
    """Default period: from = начало учёта баланса, to = today (лаг 0)."""
    r = test_client.get("/api/v1/analytics/dashboard/hours-balance?lag_days=0")
    assert r.status_code == 200
    body = r.json()
    today = date.today()
    period = body["period"]
    assert period["from"] == "2026-01-01"
    assert period["to"] == today.isoformat()


def test_hours_balance_default_lag_shifts_to(test_client):
    """Дефолтный лаг 2 рабочих дня смещает правую границу окна назад."""
    r = test_client.get("/api/v1/analytics/dashboard/hours-balance")
    assert r.status_code == 200
    body = r.json()
    today = date.today()
    to_date = date.fromisoformat(body["period"]["to"])
    assert to_date < today
    # Сдвиг минимум 2 календарных дня (т.к. 2 рабочих дня всегда ≥ 2 календарных)
    assert (today - to_date).days >= 2


def test_hours_balance_explicit_to_ignores_lag(test_client):
    """Явный to= игнорирует lag_days."""
    r = test_client.get(
        "/api/v1/analytics/dashboard/hours-balance?to=2026-05-31&lag_days=5"
    )
    assert r.status_code == 200
    assert r.json()["period"]["to"] == "2026-05-31"


# ---------------------------------------------------------------------------
# Task 7: drill-in endpoint
# ---------------------------------------------------------------------------


def test_drill_in_404_on_missing_employee(test_client):
    """Non-existent employee id → 404."""
    r = test_client.get("/api/v1/analytics/dashboard/hours-balance/no-such-id")
    assert r.status_code == 404


def test_drill_in_returns_kpi_monthly_days(test_client, test_db_session):
    """Seed Employee + Issue + Worklog; verify shape and February overtime."""
    # Seed
    test_db_session.add(Project(
        id="proj-hb1",
        jira_project_id="HB-1",
        key="HB",
        name="HB Project",
    ))
    test_db_session.add(Employee(
        id="emp-hb1",
        jira_account_id="jira-hb1",
        display_name="Тестов Иван",
        is_active=True,
    ))
    test_db_session.add(Issue(
        id="iss-hb1",
        jira_issue_id="HB-100",
        key="HB-1",
        summary="Test issue",
        issue_type="Task",
        status="Open",
        project_id="proj-hb1",
    ))
    # 10 hours on a Tuesday in February (2026-02-03) → overtime on that day
    test_db_session.add(Worklog(
        id="wl-hb1",
        jira_worklog_id="j-hb1",
        issue_id="iss-hb1",
        employee_id="emp-hb1",
        hours=10.0,
        time_spent_seconds=int(10 * 3600),
        started_at=datetime(2026, 2, 3, 10, 0),
    ))
    test_db_session.commit()

    r = test_client.get(
        "/api/v1/analytics/dashboard/hours-balance/emp-hb1",
        params={"from": "2026-02-01", "to": "2026-02-28"},
    )
    assert r.status_code == 200
    body = r.json()

    # Top-level keys
    assert "employee" in body
    assert "kpi" in body
    assert "monthly" in body
    assert "days" in body

    # employee shape
    emp = body["employee"]
    assert emp["id"] == "emp-hb1"
    assert emp["full_name"] == "Тестов Иван"

    # kpi shape
    kpi = body["kpi"]
    assert "balance_hours" in kpi
    assert "overtime_days" in kpi
    assert "skip_days" in kpi

    # monthly is a list
    assert isinstance(body["monthly"], list)

    # days is a list
    assert isinstance(body["days"], list)

    # February entry has overtime_days >= 1
    feb_entries = [m for m in body["monthly"] if m["month"] == 2]
    assert len(feb_entries) == 1
    assert feb_entries[0]["overtime_days"] >= 1


def test_hours_balance_hides_leaver_before_selected_quarter(test_client, test_db_session):
    """Выбывший в Q3 не виден в балансе Q4, но виден в балансе Q3."""
    from app.models.employee_team import EmployeeTeam

    stay = Employee(jira_account_id="acc-stay", display_name="Остался", is_active=True)
    left = Employee(jira_account_id="acc-left", display_name="Выбыл", is_active=True)
    test_db_session.add_all([stay, left])
    test_db_session.flush()
    test_db_session.add_all([
        EmployeeTeam(employee_id=stay.id, team="T", is_primary=True),
        EmployeeTeam(employee_id=left.id, team="T", is_primary=True, left_at=date(2026, 7, 20)),
    ])
    test_db_session.commit()

    def names(quarter: int) -> set[str]:
        r = test_client.get(
            "/api/v1/analytics/dashboard/hours-balance",
            params={"teams": "T", "from": "2026-01-01", "to": "2026-10-19",
                    "year": 2026, "quarter": quarter},
        )
        assert r.status_code == 200
        return {e["full_name"] for e in r.json()["employees"]}

    assert names(4) == {"Остался"}
    assert names(3) == {"Остался", "Выбыл"}


# ---------------------------------------------------------------------------
# Сброс отклонений до даты и оплаченные переработки
# ---------------------------------------------------------------------------


def _seed_worker(db, emp_id="emp-rp", hours=10.0, day=datetime(2026, 2, 3, 10, 0)):
    """Сотрудник с одним списанием: вторник 3 февраля 2026, 10 ч при норме 8."""
    db.add(Project(id="proj-rp", jira_project_id="RP-1", key="RP", name="RP"))
    db.add(Employee(id=emp_id, jira_account_id=f"jira-{emp_id}", display_name="Тестов Пётр", is_active=True))
    db.add(Issue(
        id="iss-rp", jira_issue_id="RP-100", key="RP-1", summary="t",
        issue_type="Task", status="Open", project_id="proj-rp",
    ))
    db.add(Worklog(
        id="wl-rp", jira_worklog_id="j-rp", issue_id="iss-rp", employee_id=emp_id,
        hours=hours, time_spent_seconds=int(hours * 3600), started_at=day,
    ))
    db.commit()


def test_balance_window_does_not_restart_in_new_year(test_client, monkeypatch):
    """В новом году окно по умолчанию не переезжает на 1 января — баланс копится дальше."""
    from app.api.endpoints import analytics
    from app.services.hours_balance_service import DEFAULT_BALANCE_START

    class NextYear(date):
        @classmethod
        def today(cls):
            return date(DEFAULT_BALANCE_START.year + 1, 2, 10)

    monkeypatch.setattr(analytics, "date", NextYear)
    body = test_client.get("/api/v1/analytics/dashboard/hours-balance?lag_days=0").json()
    assert body["period"]["from"] == DEFAULT_BALANCE_START.isoformat()
    assert body["period"]["to"] == f"{DEFAULT_BALANCE_START.year + 1}-02-10"


def test_reset_endpoint_moves_start_and_can_be_cleared(test_client, test_db_session):
    _seed_worker(test_db_session)
    url = "/api/v1/analytics/dashboard/hours-balance"
    window = {"to": "2026-03-31", "lag_days": 0}

    r = test_client.put(f"{url}/reset", json={"employee_ids": ["emp-rp"], "reset_date": "2026-03-01"})
    assert r.status_code == 200
    assert r.json() == {"updated": 1}

    body = test_client.get(url, params=window).json()
    assert body["period"]["from"] == "2026-03-01"
    emp = body["employees"][0]
    assert emp["reset_date"] == "2026-03-01"
    assert emp["overtime_days"] == 0  # февральская переработка до даты сброса

    detail = test_client.get(f"{url}/emp-rp", params=window).json()
    assert detail["period"]["from"] == "2026-03-01"
    assert detail["reset"]["date"] == "2026-03-01"
    assert detail["reset"]["by"]

    r = test_client.put(f"{url}/reset", json={"employee_ids": ["emp-rp"], "reset_date": None})
    assert r.status_code == 200
    body = test_client.get(url, params=window).json()
    assert body["employees"][0]["reset_date"] is None
    assert body["employees"][0]["overtime_days"] == 1
    assert test_client.get(f"{url}/emp-rp", params=window).json()["reset"] is None


def test_reset_endpoint_requires_employees(test_client):
    r = test_client.put(
        "/api/v1/analytics/dashboard/hours-balance/reset",
        json={"employee_ids": [], "reset_date": "2026-03-01"},
    )
    assert r.status_code == 422


def test_paid_day_endpoint_excludes_overtime(test_client, test_db_session):
    _seed_worker(test_db_session)
    url = "/api/v1/analytics/dashboard/hours-balance"
    window = {"from": "2026-02-03", "to": "2026-02-03"}

    r = test_client.put(f"{url}/emp-rp/paid-days", json={"day": "2026-02-03", "paid": True})
    assert r.status_code == 200

    body = test_client.get(url, params=window).json()
    emp = body["employees"][0]
    assert (emp["overtime_days"], emp["balance_hours"]) == (0, 0)
    assert (emp["paid_days"], emp["paid_hours"]) == (1, 2.0)
    assert body["team_summary"]["paid_hours"] == 2.0

    detail = test_client.get(f"{url}/emp-rp", params=window).json()
    assert (detail["kpi"]["paid_days"], detail["kpi"]["paid_hours"]) == (1, 2.0)
    day = detail["days"][0]
    assert (day["kind"], day["delta"], day["paid_hours"]) == ("paid", 0, 2.0)
    assert day["paid_by"]

    r = test_client.put(f"{url}/emp-rp/paid-days", json={"day": "2026-02-03", "paid": False})
    assert r.status_code == 200
    detail = test_client.get(f"{url}/emp-rp", params=window).json()
    assert (detail["days"][0]["kind"], detail["days"][0]["overtime_hours"]) == ("overtime", 2.0)
    assert detail["kpi"]["paid_days"] == 0


def test_paid_day_endpoint_404_on_missing_employee(test_client):
    r = test_client.put(
        "/api/v1/analytics/dashboard/hours-balance/no-such-id/paid-days",
        json={"day": "2026-02-03", "paid": True},
    )
    assert r.status_code == 404


def test_reset_endpoint_rejects_date_before_counting_start(test_client, test_db_session):
    """Дата раньше начала учёта ничего не меняет — её не принимаем."""
    _seed_worker(test_db_session)
    r = test_client.put(
        "/api/v1/analytics/dashboard/hours-balance/reset",
        json={"employee_ids": ["emp-rp"], "reset_date": "2025-06-01"},
    )
    assert r.status_code == 422
    assert "01.01.2026" in r.json()["detail"]


def _seed_team_with_leaver(db):
    from app.models.employee_team import EmployeeTeam

    stay = Employee(id="emp-stay", jira_account_id="acc-stay", display_name="Остался", is_active=True)
    left = Employee(id="emp-left", jira_account_id="acc-left", display_name="Выбыл", is_active=True)
    db.add_all([stay, left])
    db.flush()
    db.add_all([
        EmployeeTeam(employee_id=stay.id, team="T", is_primary=True),
        EmployeeTeam(employee_id=left.id, team="T", is_primary=True, left_at=date(2026, 7, 20)),
    ])
    db.commit()


def test_leaver_before_reset_date_is_hidden(test_client, test_db_session):
    """Общий сброс позже ухода из команды: у выбывшего считать нечего — в виджете его нет."""
    _seed_team_with_leaver(test_db_session)
    url = "/api/v1/analytics/dashboard/hours-balance"
    window = {"teams": "T", "to": "2026-10-19", "year": 2026, "quarter": 3}

    def names() -> set[str]:
        return {e["full_name"] for e in test_client.get(url, params=window).json()["employees"]}

    assert names() == {"Остался", "Выбыл"}
    test_client.put(
        f"{url}/reset", json={"employee_ids": ["emp-stay", "emp-left"], "reset_date": "2026-08-01"}
    )
    assert names() == {"Остался"}


def test_reset_after_window_end_keeps_members_visible(test_client, test_db_session):
    """Сброс на дату позже конца окна (лаг): сотрудник остаётся в виджете — сброс можно убрать."""
    _seed_team_with_leaver(test_db_session)
    url = "/api/v1/analytics/dashboard/hours-balance"
    test_client.put(f"{url}/reset", json={"employee_ids": ["emp-stay"], "reset_date": "2026-10-21"})

    body = test_client.get(
        url, params={"teams": "T", "to": "2026-10-19", "year": 2026, "quarter": 4}
    ).json()
    assert [(e["full_name"], e["reset_date"], e["balance_hours"]) for e in body["employees"]] == [
        ("Остался", "2026-10-21", 0),
    ]


def test_group_filter_and_flow_follow_reset_window(test_client, test_db_session, monkeypatch):
    """После общего сброса состав групп и переток считаются с даты сброса, а не с начала учёта."""
    from app.api.endpoints import analytics

    _seed_team_with_leaver(test_db_session)
    seen: dict[str, date] = {}

    def fake_subgroups(db, subgroups, teams, from_, to_):
        seen["subgroups"] = from_
        return None

    def fake_flow(db, teams, from_, to_):
        seen["flow"] = from_
        return []

    monkeypatch.setattr(analytics, "subgroup_employee_ids", fake_subgroups)
    monkeypatch.setattr(analytics, "flow_for_teams", fake_flow)
    url = "/api/v1/analytics/dashboard/hours-balance"
    test_client.put(f"{url}/reset", json={"employee_ids": ["emp-stay"], "reset_date": "2026-09-01"})

    r = test_client.get(url, params={"teams": "T", "to": "2026-10-19", "year": 2026, "quarter": 4})
    assert r.status_code == 200
    assert seen == {"subgroups": date(2026, 9, 1), "flow": date(2026, 9, 1)}
