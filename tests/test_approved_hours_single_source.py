"""Утверждённые часы одинаковы во всех разделах; утверждённый сценарий защищён."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.auth_deps import get_current_user
from app.database import get_db
from app.main import app
from app.models import BacklogItem, Issue, PlanningScenario, Project, ResourcePlan, ScenarioAllocation
from app.models.user import UserRole
from app.services.executive_dashboard_service import ExecutiveDashboardService
from app.services.plan_common import quarter_bounds, role_breakdown
from app.services.project_quarters import approved_by_issue, plan_view


@pytest.fixture
def client(db_session):
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db)


@pytest.fixture
def approved(client, db_session):
    """Проект утверждён на 100 ч разработки, после чего оценка в Jira выросла до 900."""
    db = db_session
    db.add(Project(id="p", key="P", name="P", jira_project_id="p"))
    db.add(Issue(id="i", jira_issue_id="i", key="P-1", summary="Проект", issue_type="RFA",
                 status="В работе", project_id="p", team="A", category="initiatives_rfa"))
    db.add(BacklogItem(id="b", title="Проект", issue_id="i", estimate_dev_hours=100))
    db.add(PlanningScenario(id="s", name="План", team="A", year=2026, quarter="Q4", status="draft"))
    db.flush()
    db.add(ScenarioAllocation(id="a", scenario_id="s", backlog_item_id="b", included_flag=True, planned_hours=100))
    db.add(ResourcePlan(id="rp", scenario_id="s", team="A", year=2026, quarter="Q4", status="ready"))
    db.commit()
    response = client.post("/api/v1/planning/scenarios/s/approve")
    assert response.status_code == 200, response.text
    db.get(BacklogItem, "b").estimate_dev_hours = 900
    db.commit()
    return db


def test_every_screen_reads_approved_hours(approved, client):
    db = approved
    row = plan_view(db, [db.get(ScenarioAllocation, "a")])[0]
    assert row.planned_hours == 100
    assert approved_by_issue(db, db.get(PlanningScenario, "s"))["i"]["dev"] == 100
    end = quarter_bounds(2026, 4)[1]
    assert role_breakdown(db, ["rp"], ["i"], {"i": {"i"}}, end, set())["i"]["plan"]["dev"] == 100
    facts = ExecutiveDashboardService(db).aggregate(year=2026, quarter=4, teams=["A"])
    assert {r["role"]: r["plan"] for r in facts.plan_fact_by_role}["Разработка"] == 100
    page = client.get("/api/v1/planning/scenarios/s/allocations").json()
    assert page[0]["planned_hours"] == 100
    # Чтение не переписывает исходную карточку.
    assert db.get(BacklogItem, "b").estimate_dev_hours == 900


def test_approved_scenario_is_protected(approved, client):
    url = "/api/v1/planning/scenarios/s"
    assert client.delete(url).status_code == 409
    assert client.patch(url, json={"team": "B"}).status_code == 409
    assert approved.get(PlanningScenario, "s").team == "A"


def test_manager_cannot_touch_other_team_draft(client, db_session):
    db_session.add(PlanningScenario(id="s", name="План", team="A", year=2026, quarter="Q4", status="draft"))
    db_session.commit()
    old = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id="u", role=UserRole.manager, default_team="B")
    try:
        assert client.delete("/api/v1/planning/scenarios/s").status_code == 403
        assert client.patch("/api/v1/planning/scenarios/s", json={"name": "X"}).status_code == 403
        assert client.post("/api/v1/planning/scenarios", json={
            "name": "Чужой", "team": "A", "year": 2026, "quarter": 4}).status_code == 403
    finally:
        app.dependency_overrides[get_current_user] = old


def test_changed_hours_mark_resource_plan_stale(client, db_session):
    db = db_session
    db.add(PlanningScenario(id="s", name="План", team="A", year=2026, quarter="Q4", status="draft"))
    db.add(BacklogItem(id="b", title="Идея", estimate_dev_hours=10))
    db.flush()
    db.add(ScenarioAllocation(id="a", scenario_id="s", backlog_item_id="b", included_flag=True, planned_hours=10))
    db.add(ResourcePlan(id="rp", scenario_id="s", team="A", year=2026, quarter="Q4", status="ready"))
    db.commit()
    response = client.patch("/api/v1/planning/scenarios/s/allocations/a/override",
                            json={"dev": 40})
    assert response.status_code == 200, response.text
    db.expire_all()
    assert db.get(ResourcePlan, "rp").status == "stale"
