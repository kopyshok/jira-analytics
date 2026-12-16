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


def _included_project(db, *, zeros=False):
    """Проект уже отмечен. Как у RFA-5007, часы есть только на этапе команды."""
    project = db.get(BacklogItem, "P")
    row = ScenarioAllocation(scenario_id="one", backlog_item_id="P", included_flag=True, planned_hours=0)
    for role in HOURS:
        setattr(project, f"estimate_{role}_hours", None)
        if zeros:
            setattr(row, f"override_estimate_{role}_hours", 0)
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("zeros", [False, True])
def test_included_project_without_estimate_uses_its_only_eligible_stage(planning, zeros):
    client, db = planning
    _included_project(db, zeros=zeros)
    target = client.get(ESTIMATES, params=dict(SCOPE, scenario="one")).json()["P"]
    [line] = client.get(f"{SCENARIOS}/one/allocations").json()
    assert line["included"] and line["planned_hours"] == sum(HOURS.values())
    assert {k: line[f"override_estimate_{k}_hours"] for k in HOURS} == {k: target[k] for k in HOURS} == HOURS
    assert not db.query(TeamEstimate).count()


def test_direct_export_and_resource_calculation_before_opening_draft(planning):
    from app.models import ResourcePlan
    from app.services.allocation_estimates import effective_estimate_hours
    from app.services.resource_planning_service import ResourcePlanningService

    _, db = planning
    row = _included_project(db)
    [export] = export_rows(db, db.get(PlanningScenario, "one"), [row])
    assert effective_estimate_hours(export) == HOURS
    plan = ResourcePlan(scenario_id="one", team="A", year=2027, quarter="Q1")
    loaded = ResourcePlanningService(db)._load_alloc_by_item(plan)
    assert effective_estimate_hours(loaded["P"]) == HOURS
    assert not row.planned_hours and not db.dirty


def test_quarter_card_shows_same_draft_even_before_it_was_opened(planning):
    client, db = planning
    _included_project(db)
    card = client.get("/api/v1/backlog/project-quarters/P", params={"team": "A"}).json()
    assert [draft["hours"] for draft in card["drafts"]] == [HOURS]


def test_included_estimate_does_not_change_with_stage_or_team(planning):
    client, db = planning
    row = _included_project(db)
    row.override_estimate_dev_hours = 12
    row.planned_hours = 12
    db.commit()
    [line] = client.get(f"{SCENARIOS}/one/allocations").json()
    assert line["planned_hours"] == 12 and line["override_estimate_dev_hours"] == 12
    assert client.post(f"{SCENARIOS}/one/approve").is_success
    assert client.get(ESTIMATES, params=dict(SCOPE, scenario="one")).json()["P"]["dev"] == 12


def test_approve_without_opening_and_preserve_estimate_on_revert(planning):
    client, db = planning
    _included_project(db)
    url = f"{SCENARIOS}/one"
    assert client.post(url + "/approve").is_success
    db.get(BacklogItem, "E").estimate_dev_hours = 120
    db.commit()
    assert client.get(ESTIMATES, params=dict(SCOPE, scenario="one")).json()["P"] == HOURS
    assert client.post(url + "/revert-to-draft").is_success
    [line] = client.get(url + "/allocations").json()
    assert line["planned_hours"] == 70 and line["override_estimate_dev_hours"] == 24


def test_return_to_draft_fills_only_missing_estimate_without_rewriting_history(planning):
    from app.services.project_quarters import approved_hours

    client, db = planning
    row = _included_project(db)
    url = f"{SCENARIOS}/one"
    db.get(Issue, "E").status_category = "indeterminate"
    db.commit()
    assert client.post(url + "/approve").is_success
    db.get(Issue, "E").status_category = "new"
    db.commit()
    assert not client.get(url + "/allocations").json()[0]["planned_hours"]
    assert client.post(url + "/revert-to-draft").is_success
    db.refresh(row)
    assert row.planned_hours == 70
    assert approved_hours(db, "one")["P"] == dict.fromkeys(HOURS, 0)


def test_included_manual_zero_has_priority_over_stage(planning):
    client, db = planning
    row = _included_project(db)
    payload = dict(SCOPE, scenario="one", hours=dict.fromkeys(HOURS, 0))
    assert client.put(ESTIMATES + "/P", json=payload).is_success
    [line] = client.get(f"{SCENARIOS}/one/allocations").json()
    assert line["project_estimate"] == "project" and not line["planned_hours"]
    [export] = export_rows(db, db.get(PlanningScenario, "one"), [row])
    assert not export.planned_hours and not export.override_estimate_dev_hours
    assert client.post(f"{SCENARIOS}/one/approve").is_success
    assert client.get(ESTIMATES, params=dict(SCOPE, scenario="one")).json()["P"] == payload["hours"]
