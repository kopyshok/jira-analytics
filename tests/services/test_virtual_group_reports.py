"""Совместный выбор групп и команд при планировании по проектам."""

from datetime import date, datetime

import pytest

from app.api.endpoints.team_desk import get_overview
from app.models import (
    BacklogItem, Category, Employee, EmployeeTeam, Issue, PlanningScenario,
    Project, ScenarioAllocation, ScenarioAllocationSnapshot, ScenarioRevision,
    Team, TeamSubgroup, Worklog,
)
from app.services import subgroup_filter as sf
from app.services.analytics_service import AnalyticsService
from app.services.projects_service import ProjectsService
from tests.subgroup_fixtures import share


@pytest.fixture
def reports(db_session):
    db = db_session
    split = Team(name="A", has_subgroups=True)
    db.add_all([
        split, Team(name="B", has_subgroups=False),
        Project(id="p", jira_project_id="p", key="P", name="P"),
        Category(code="dev", label="Разработка", color="#123456"),
    ])
    db.flush()
    groups = [TeamSubgroup(team_id=split.id, name=name) for name in ("X", "Y")]
    db.add_all(groups)
    db.flush()
    x, y = [group.id for group in groups]
    for team in ("A", "B"):
        db.add(PlanningScenario(id=team, name=team, year=2026, quarter="Q4",
                                status="approved", team=team))
    for key, team, gid in [("P-1", "A", x), ("P-2", "A", y), ("P-3", "B", None), ("P-4", "A", None)]:
        db.add(Employee(id=key, jira_account_id=key, display_name=key, role="dev", is_active=True))
        db.add(Issue(
            id=key, jira_issue_id=key, key=key, summary=key, team=team,
            issue_type="Epic", status="Open", status_category="new", project_id="p",
            assigned_subgroup_id=gid, effective_subgroup_id=gid, category="dev",
        ))
        db.flush()
        db.add(EmployeeTeam(employee_id=key, team=team, is_primary=True, joined_at=date(2020, 1, 1)))
        if gid:
            db.add(share(key, team, gid))
        db.add(Worklog(jira_worklog_id=key, issue_id=key, employee_id=key,
                       started_at=datetime(2026, 11, 2, 10), time_spent_seconds=3600, hours=1.0))
        db.add(BacklogItem(id=key, issue_id=key, title=key, estimate_dev_hours=8))
        db.flush()
        db.add(ScenarioAllocation(scenario_id=team, backlog_item_id=key, included_flag=True))
    db.commit()
    return x, y


def test_approved_leaf_epics_keep_their_plan(db_session, reports):
    svc = AnalyticsService(db_session)
    whole = svc.get_dashboard_projects(2026, 4, teams=["A"])
    grouped = svc.get_dashboard_projects(2026, 4, teams=["A"], subgroups=[*reports, sf.NO_SUBGROUP_TOKEN])
    assert grouped.total_plan_hours == whole.total_plan_hours == 24
    assert grouped.total_fact_hours == whole.total_fact_hours == 3
    assert grouped.total == whole.total == 3
    for gid, key in zip([*reports, sf.NO_SUBGROUP_TOKEN], ["P-1", "P-2", "P-4"]):
        part = svc.get_dashboard_projects(2026, 4, teams=["A"], subgroups=[gid])
        assert [(p.issue_key, p.plan_hours) for p in part.projects] == [(key, 8)]


def test_mixed_teams_keep_projects_of_unsplit_team(db_session, reports):
    x, _ = reports
    keys = ProjectsService(db_session).list_project_keys(
        year=2026, quarter=4, team_filter=["A", "B"], subgroups=[x],
    )
    assert set(keys) == {"P-1", "P-3"}
    dashboard = AnalyticsService(db_session).get_dashboard_projects(
        2026, 4, teams=["A", "B"], subgroups=[x],
    )
    assert {p.issue_key for p in dashboard.projects} == set(keys)
    assert dashboard.total_plan_hours == 16


def test_mixed_teams_keep_fact_and_people_of_unsplit_team(db_session, reports):
    x, _ = reports
    svc = AnalyticsService(db_session)
    kwargs = dict(year=2026, quarter=4, teams=["A", "B"], subgroups=[x])
    assert svc.get_hierarchical_report(**kwargs).grand_totals.fact_hours == 2
    assert sum(i.hours for i in svc.get_dashboard_categories(**kwargs).items) == 2
    assert sf.employee_ids(db_session, [x], ["A", "B"]) == {"P-1", "P-3"}


def test_unknown_group_cannot_expand_to_the_whole_team(db_session, reports):
    assert sf.employee_ids(db_session, ["missing"], ["A"]) == set()
    assert ProjectsService(db_session).list_project_keys(
        team_filter=["A"], subgroups=["missing"], year=2026, quarter=4,
    ) == []


def test_team_desk_only_ungrouped(db_session, reports):
    desk = get_overview("A", sf.NO_SUBGROUP_TOKEN, None, True, False, True, None, None, db_session, None)
    assert set(desk["employee_ids"]) == {"P-4"}


def test_approved_manual_idea_is_visible_without_an_issue(db_session, reports):
    db = db_session
    item = BacklogItem(title="Идея", team="A", estimate_dev_hours=8)
    row = ScenarioAllocation(scenario_id="A", backlog_item=item, included_flag=True)
    db.add(row)
    db.commit()
    for selected in ([], [sf.NO_SUBGROUP_TOKEN]):
        assert sf.approved_group_hours(db, [row], {"A": "A"}, selected, set()) == {row.id: None}
    assert sf.approved_group_hours(db, [row], {"A": "A"}, [reports[0]], set()) == {}


def test_legacy_plan_has_one_owner_but_other_groups_keep_actual_hours(db_session, reports):
    db = db_session
    x, y = reports
    project = db.get(Issue, "P-1")
    project.issue_type = "Инициатива"
    db.add(Issue(
        id="task", key="T-1", jira_issue_id="T-1", summary="Соседняя группа",
        issue_type="Task", team="A", effective_subgroup_id=y, status="Open", project_id="p",
        parent_id=project.id,
    ))
    db.add(ScenarioRevision(id="rev", scenario_id="A", revision_number=1,
                            approved_at=datetime(2026, 9, 15)))
    db.flush()
    db.add(ScenarioAllocationSnapshot(
        revision_id="rev", backlog_item_id=project.id, issue_id=project.id,
        title=project.key, estimate_dev_hours=16, project_people={"subgroup_id": x},
    ))
    db.add(Worklog(jira_worklog_id="task", issue_id="task", employee_id="P-1",
                   started_at=datetime(2026, 11, 3, 10), time_spent_seconds=7200, hours=2.0))
    db.commit()
    svc = AnalyticsService(db)
    whole = svc.get_dashboard_projects(2026, 4, teams=["A"])
    parts = [svc.get_dashboard_projects(2026, 4, teams=["A"], subgroups=[gid])
             for gid in [x, y, sf.NO_SUBGROUP_TOKEN]]
    # У P-1 утверждено 16 ч, хотя в карточке сейчас 8: план берём из утверждённой версии.
    assert sum(r.total_plan_hours for r in parts) == whole.total_plan_hours == 32
    assert sum(r.total_fact_hours for r in parts) == whole.total_fact_hours == 4
    assert [(p.plan_hours, p.fact_hours) for p in parts[1].projects if p.issue_key == "P-1"] == [(0, 2)]


@pytest.mark.parametrize("split", [False, True])
def test_shared_project_sums_approved_hours_only_once(db_session, reports, split):
    db = db_session
    x, y = reports
    project = db.get(Issue, "P-1")
    project.issue_type = "Инициатива"
    db.add(ScenarioRevision(id="rev", scenario_id="A", revision_number=1,
                            approved_at=datetime(2026, 9, 15)))
    db.flush()
    db.add(ScenarioAllocationSnapshot(
        revision_id="rev", backlog_item_id=project.id, issue_id=project.id,
        title=project.key, estimate_dev_hours=16,
        project_people={
            "subgroup_ids": [x, y],
            "subgroup_hours": {x: {"dev": 6}, y: {"dev": 10}} if split else {},
        },
    ))
    db.commit()
    svc = AnalyticsService(db)

    row = db.query(ScenarioAllocation).filter_by(backlog_item_id=project.id).one()
    assert sf.approved_group_hours(db, [row], {"A": "A"}, [x, y], set()) == {row.id: None}

    def hours(groups):
        response = svc.get_dashboard_projects(2026, 4, teams=["A"], subgroups=groups)
        return [r.plan_hours for r in response.projects if r.issue_key == project.key]

    assert hours(None) == hours([x, y]) == [16]
    assert hours([x]) == ([6] if split else [16])
    assert hours([y]) == ([10] if split else [0])
    assert hours([sf.NO_SUBGROUP_TOKEN]) == []
    assert project.key in ProjectsService(db).list_project_keys(
        team_filter=["A"], subgroups=[y], year=2026, quarter=4,
    )
