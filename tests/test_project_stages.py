"""Соседние эпики одной инициативы планируются отдельно по командам."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models import (BacklogItem, Employee, Issue, IssueLink, PlanningScenario,
                        Project, ProjectStage, ScenarioAllocation, Worklog)
from app.services.projects_service import ProjectsService
from app.services.project_plan_service import ProjectPlanService

URL = "/api/v1/backlog/stages"


@pytest.fixture
def setup(testclient_db_session):
    db = testclient_db_session
    db.add(Project(id="p", key="T", jira_project_id="jp", name="Test"))
    db.add(Employee(id="person", jira_account_id="a", display_name="Test"))
    db.flush()

    def issue(n, team, parent=None, category="initiatives_rfa", kind="Эпик"):
        key = f"T-{n}"
        row = Issue(id=key, key=key, summary="Без названия этапа", status="В работе",
                    project_id="p", jira_issue_id=str(n), issue_type=kind, team=team,
                    parent_id=parent, category=category, assigned_category=category)
        db.add(row)
        db.flush()
        return row

    parent = issue(1, "A", kind="Инициатива (Финансы)")
    parent.participating_teams = '["A","B","C"]'
    issue(2, "B", parent.id, "research_discovery")
    issue(3, "B", parent.id)
    issue(4, "A", parent.id)
    child = issue(5, "B", "T-2", "research_discovery", "Задача")
    child.assigned_category = None
    issue(6, "B", parent.id, "research_discovery")
    db.add(IssueLink(source_issue_id="T-3", target_issue_id="T-2", link_type="relates"))
    for n, month, hours in [(5, 3, 34), (3, 4, 2), (4, 4, 77)]:
        db.add(Worklog(jira_worklog_id=str(n), started_at=datetime(2027, month, 1),
                       issue_id=f"T-{n}", employee_id="person", hours=hours,
                       time_spent_seconds=int(hours * 3600)))
    for team in ("A", "B"):
        db.add(PlanningScenario(id=team, name=team, team=team, status="draft", year=2027, quarter="Q1"))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app), db
    finally:
        app.dependency_overrides.pop(get_db)


def link(client):
    result = client.put(URL + "/T-3", json={"team": "B", "kind": "delivery", "peer": "T-2"})
    assert result.status_code == 200, result.text


def test_candidates_and_missing(setup):
    client, db = setup
    data = client.get(URL, params={"team": "B"}).json()
    assert {row["key"] for row in data["items"]} == {"T-2", "T-3", "T-6"}
    assert next(row for row in data["items"] if row["key"] == "T-3")["jira_links"] == ["T-2"]
    assert client.get(URL, params={"team": "C"}).json()["missing"][0]["key"] == "T-1"
    assert client.get(URL, params={"team": "A"}).json()["missing"] == []
    bad = client.put(URL + "/T-3", json={"team": "B", "kind": "delivery", "peer": "T-4"})
    assert bad.status_code == 422
    assert not db.query(ProjectStage).count()


def test_link_and_history(setup):
    client, db = setup
    link(client)
    assert db.get(ProjectStage, "T-2").peer_id == "T-3"
    assert db.get(ProjectStage, "T-3").peer_id == "T-2"
    assert db.get(Issue, "T-5").category == "initiatives_rfa"
    assert db.get(Issue, "T-6").category == "research_discovery"
    # Связь между этапами не добавляет их в сценарии отдельными работами.
    assert db.query(ScenarioAllocation).count() == 0
    detail = ProjectsService(db).get_project_detail("T-3")
    assert detail.total_hours == 36
    assert {s["key"]: s["quarters"] for s in detail.stages} == {
        "T-2": {"2027-Q1": 34}, "T-3": {"2027-Q2": 2},
    }
    assert client.put(URL + "/T-3", json={"team": "B", "kind": "delivery"}).status_code == 409
    assert client.put(URL + "/T-6", json={"team": "B", "kind": "discovery", "peer": "T-3"}).status_code == 409


def test_independent_decisions(setup):
    client, db = setup
    assert client.put(URL + "/T-2", json={"team": "B", "kind": "discovery", "expected": "2027-Q2"}).is_success
    assert client.put(URL + "/T-6", json={"team": "B", "kind": "estimate"}).status_code == 422
    assert not db.query(BacklogItem).filter_by(issue_id="T-6", archived_at=None).count()
    assert db.get(ProjectStage, "T-2").expected == "2027-Q2"
    assert client.put(URL + "/T-3", json={"team": "B", "kind": "delivery", "standalone": True}).is_success
    assert db.get(ProjectStage, "T-3").standalone


def test_separate_quarters_and_one_row_if_both_approved(setup):
    client, db = setup
    link(client)
    scenario = db.get(PlanningScenario, "B")
    scenario.status = "approved"
    second = PlanningScenario(id="next", name="Next", team="B", status="approved", year=2027, quarter="Q2")
    db.add(second)
    # В исторических версиях команды могли утвердить этапы в разных кварталах.
    db.flush()
    for issue_id, plan_id in [("T-2", "B"), ("T-3", "next")]:
        item = db.query(BacklogItem).filter_by(issue_id=issue_id).one_or_none()
        if item is None:
            item = BacklogItem(issue_id=issue_id, title=issue_id)
            db.add(item)
            db.flush()
        db.add(ScenarioAllocation(scenario_id=plan_id, backlog_item_id=item.id, included_flag=True))
    db.commit()
    service = ProjectsService(db)
    def projects(quarter):
        return [(p.key, p.total_hours) for p in service.list_projects(
            team_filter=["B"], year=2027, quarter=quarter)]

    assert projects(1) == [("T-2", 34)]
    assert projects(2) == [("T-3", 2)]
    second.quarter = "Q1"
    db.commit()
    assert projects(1) == [("T-3", 34)]
    assert service.list_project_keys(team_filter=["B"], year=2027, quarter=1) == ["T-3"]
    portfolio = ProjectPlanService(db).get_portfolio(["T-2", "T-3"], year=2027, quarter=2)
    assert len(portfolio["projects"]) == 1
    assert portfolio["projects"][0]["external_hours"] == 36


def test_detach_and_recheck_after_jira_transfer(setup):
    client, db = setup
    link(client)
    version = db.get(ProjectStage, "T-2").version
    assert client.put(URL + "/T-2", json={
        "team": "B", "kind": "discovery", "standalone": True, "version": version,
    }).is_success
    assert db.get(ProjectStage, "T-3").peer_id is None
    assert ProjectsService(db).get_project_detail("T-3").total_hours == 2
    assert client.put(URL + "/T-2", json={
        "team": "B", "kind": "discovery", "peer": "T-3",
        "version": db.get(ProjectStage, "T-2").version,
        "peer_version": db.get(ProjectStage, "T-3").version,
    }).is_success
    db.get(Issue, "T-2").team = "A"
    db.commit()
    assert ProjectsService(db).get_project_detail("T-3").total_hours == 2
