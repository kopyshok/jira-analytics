"""В утверждённом плане этапы проекта служат справкой, часы остаются у проекта."""
from datetime import datetime

import pytest

from app.api.endpoints.backlog import list_backlog_items
from app.models import (
    BacklogItem, Employee, Issue, PlanningScenario, Project, ScenarioAllocation,
    ScenarioAllocationSnapshot, ScenarioRevision,
)
from app.models.project_stage import TeamProjectQuarter


@pytest.fixture
def approved(db_session):
    db = db_session
    db.add(Project(id="pr", jira_project_id="pr", key="T", name="Проекты"))
    db.add(Employee(id="dev", jira_account_id="dev", display_name="Разработчик"))
    db.add(PlanningScenario(id="plan", name="План", status="approved", team="A", year=2027, quarter="Q1"))
    db.flush()
    db.add(Issue(id="P", key="P", jira_issue_id="P", project_id="pr", summary="Проект",
                 issue_type="Инициатива", status="Open", team="B", participating_teams='["A","B"]',
                 assignee_display_name="Аналитик владельца"))
    db.add(ScenarioRevision(id="rev", scenario_id="plan", revision_number=1, approved_at=datetime(2026, 12, 1)))
    db.flush()
    db.add(BacklogItem(id="bi", issue_id="P", title="Проект", customer="Заказчик владельца"))
    db.flush()
    db.add(ScenarioAllocation(scenario_id="plan", backlog_item_id="bi", included_flag=True, planned_hours=125))
    db.add(ScenarioAllocationSnapshot(
        id="snap", revision_id="rev", backlog_item_id="bi", issue_id="P", title="Проект",
        project_people={"assignee_display_name": None, "developer_display_name": None},
        override_estimate_analyst_hours=40, override_estimate_dev_hours=60, priority=2,
    ))
    db.commit()
    return db


def stage(db, key, team="A", kind="delivery", category="initiatives_rfa"):
    db.add(Issue(id=key, key=key, jira_issue_id=key, project_id="pr", parent_id="P",
                 summary=key, issue_type="Эпик", status="Open", team=team, category=category,
                 auto_stage=kind, assignee_display_name="Аналитик " + key))
    db.flush()


def quarterly(db, teams="A"):
    row, = list_backlog_items(None, "quarterly", teams, None, db, 2027, 1)
    return row


@pytest.mark.parametrize("teams", ["A", "A,B", None])
def test_project_includes_only_its_planning_teams_stages(approved, teams):
    db = approved
    stage(db, "D")
    stage(db, "R", kind="discovery", category="research_discovery")
    stage(db, "X", team="B")
    stage(db, "Z", category="archive")
    db.add(BacklogItem(id="delivery", issue_id="D", title="Сдача", developer_employee_id="dev",
                       customer="Заказчик этапа", estimate_dev_hours=500))
    db.commit()
    row = quarterly(db, teams)
    assert [c.key for c in row.children] == ["D", "R"]
    delivery, discovery = row.children
    assert (delivery.stage_kind, discovery.stage_kind) == ("delivery", "discovery")
    assert (delivery.assignee_display_name, delivery.developer_display_name, delivery.customer) == (
        "Аналитик D", "Разработчик", "Заказчик этапа")
    assert discovery.assignee_display_name == "Аналитик R"
    assert row.estimate_hours == 100 and row.priority == 2
    assert delivery.estimate_dev_hours is None
    assert row.assignee_display_name is None and row.customer is None
    assert row.current_people.people_source_key == "D"
    assert row.current_people.developer_display_name == "Разработчик"
    # Заказчик — проектный: из карточки проекта, а не с этапа.
    assert row.current_people.customer == "Заказчик владельца"


def test_empty_approval_uses_only_own_card_as_reference(approved):
    db = approved
    # Чужая карточка участников не даёт, заказчик проекта общий для команд.
    current = quarterly(db).current_people
    assert (current.assignee_display_name, current.customer) == (None, "Заказчик владельца")
    project = db.get(Issue, "P")
    project.team = "A"
    project.participating_teams = '["A"]'
    db.commit()
    row = quarterly(db)
    assert not row.children
    assert row.current_people.people_source_key == "P"
    assert row.current_people.assignee_display_name == "Аналитик владельца"
    assert row.current_people.customer == "Заказчик владельца"
    assert row.customer is None


def test_partial_approval_never_mixes_in_current_names(approved):
    db = approved
    stage(db, "D")
    snap = db.get(ScenarioAllocationSnapshot, "snap")
    snap.project_people = {"assignee_display_name": "На дату решения"}
    db.commit()
    row = quarterly(db)
    assert row.assignee_display_name == "На дату решения"
    assert row.current_people is None
    assert row.children[0].assignee_display_name == "Аналитик D"


def test_current_project_assignments_take_precedence_over_stage_as_reference(approved):
    db = approved
    stage(db, "D")
    db.add(BacklogItem(id="delivery", issue_id="D", title="Сдача", customer="Заказчик этапа"))
    for team, quarter in [("A", 1), ("B", 1), ("A", 2)]:
        db.add(TeamProjectQuarter(project_id="P", team=team, year=2027, quarter=quarter,
                                  assignee_name=f"Аналитик {team}{quarter}"))
    db.commit()
    row = quarterly(db)
    assert row.assignee_display_name is None
    assert row.current_people.people_source_key == "P"
    assert row.current_people.assignee_display_name == "Аналитик A1"
    assert row.current_people.customer == "Заказчик владельца"
    assert row.children[0].customer == "Заказчик этапа"
