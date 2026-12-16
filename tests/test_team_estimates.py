"""Оценка на квартал в бэклоге и разных черновиках команды."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models import (BacklogItem, Employee, Issue, PlanningScenario, Project,
                        ScenarioAllocation, Worklog)
from app.models.team_estimate import TeamEstimate
from app.services.planning_candidates import export_rows

SCENARIOS = "/api/v1/planning/scenarios"
ESTIMATES = "/api/v1/backlog/team-estimates"
SCOPE = dict(team="A", year=2027, quarter=1)
HOURS = dict(analyst=30, dev=24, qa=16, opo=0)


@pytest.fixture
def planning(testclient_db_session):
    db = testclient_db_session
    db.add(Project(id="p", key="T", jira_project_id="jp", name="Test"))
    db.flush()
    for key, team, parent in [("P", "B", None), ("E", "A", "P"), ("F", "B", "P")]:
        db.add(Issue(id=key, key=key, jira_issue_id=key, summary=key, project_id="p", team=team,
                     participating_teams='["A","B"]', status="Backlog", status_category="new",
                     issue_type="Эпик" if parent else "Инициатива", parent_id=parent,
                     category="initiatives_rfa", assigned_category="initiatives_rfa"))
        db.flush()
        db.add(BacklogItem(id=key, issue_id=key, title=key, estimate_analyst_hours=30 if key == "E" else 500,
                           estimate_dev_hours=24, estimate_qa_hours=16))
    for key in ["one", "two"]:
        db.add(PlanningScenario(id=key, name="План", team="A", status="draft", year=2027, quarter="Q1"))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app), db
    finally:
        app.dependency_overrides.pop(get_db)


def test_open_epic_suggested_before_selection_and_counted_only_once(planning):
    client, db = planning
    for params in [SCOPE, dict(SCOPE, scenario="one")]:
        row = client.get(ESTIMATES, params=params).json()["P"]
        assert {k: row[k] for k in HOURS} == HOURS
        assert row["epic"] == "E"
    assert not db.query(TeamEstimate).count()
    plan = db.get(PlanningScenario, "one")
    [line] = export_rows(db, plan, [])
    assert line.override_estimate_dev_hours == 24 and not line.planned_hours
    url = f"{SCENARIOS}/one/allocations"
    [candidate] = client.get(url).json()
    assert candidate["jira_key"] == "P" and not candidate["included"]
    assert candidate["override_estimate_analyst_hours"] == 30
    assert not candidate["planned_hours"]
    selected = client.patch(url + "/" + candidate["id"], json={"included": True})
    assert selected.json()["planned_hours"] == 70
    db.get(BacklogItem, "E").estimate_analyst_hours = 100
    db.commit()
    assert client.get(url).json()[0]["planned_hours"] == 70
    assert client.post(f"{SCENARIOS}/one/approve").is_success
    assert client.get(url).json()[0]["override_estimate_analyst_hours"] == 30
    assert client.get(ESTIMATES, params=dict(SCOPE, scenario="one")).json()["P"] == HOURS


@pytest.mark.parametrize("reason", ["closed", "multiple", "in_progress", "worklog", "previous", "project"])
def test_do_not_suggest_ambiguous_or_used_hours(planning, reason):
    client, db = planning
    if reason == "closed":
        db.get(Issue, "E").status_category = "done"
    elif reason == "multiple":
        db.get(Issue, "F").team = "A"
    elif reason == "in_progress":
        db.get(Issue, "E").status_category = "indeterminate"
    elif reason == "worklog":
        db.add(Employee(id="person", jira_account_id="a", display_name="Test"))
        db.flush()
        db.add(Worklog(jira_worklog_id="1", started_at=datetime(2026, 12, 1),
                       issue_id="E", employee_id="person", hours=1, time_spent_seconds=3600))
    else:
        earlier = db.get(PlanningScenario, "two")
        earlier.status, earlier.year, earlier.quarter = "approved", 2026, "Q4"
        db.add(ScenarioAllocation(scenario_id="two", backlog_item_id="E" if reason == "previous" else "P",
                                  included_flag=True, planned_hours=70))
    db.commit()
    assert client.get(ESTIMATES, params=dict(SCOPE, scenario="one")).json() == {}
    [row] = client.get(f"{SCENARIOS}/one/allocations").json()
    assert not row["override_estimate_analyst_hours"]


def test_named_drafts_keep_independent_manual_estimates_including_zero(planning):
    client, db = planning
    for scenario, hours in [("one", dict(analyst=40, dev=40, qa=20, opo=0)), ("two", dict.fromkeys(HOURS, 0))]:
        response = client.put(ESTIMATES + "/P", json=dict(SCOPE, scenario=scenario, hours=hours))
        assert response.is_success
        drafts = client.get(SCENARIOS, params={"teams": "A", "year": 2027, "quarter": 1}).json()
        assert {s["id"]: s["estimate_count"] for s in drafts} == {"one": 1, "two": int(scenario == "two")}
    for scenario, total in [("two", 0), ("one", 100)]:
        url = f"{SCENARIOS}/{scenario}/allocations"
        [row] = client.get(url).json()
        assert row["project_estimate"] == "project"
        selected = client.patch(url + "/" + row["id"], json={"included": True})
        assert selected.json()["planned_hours"] == total
