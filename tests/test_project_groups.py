"""Виртуальные группы одного проекта. Общий проект не дублирует строки плана."""
import pytest

from app.models import Issue, Team, TeamSubgroup
from tests.test_team_estimates import ESTIMATES, HOURS, SCENARIOS, SCOPE
from tests.test_team_estimates import planning  # noqa: F401

BACKLOG = "/api/v1/backlog"
GROUPS = BACKLOG + "/project-groups/P"
PARTS = {"a": dict(HOURS, dev=0), "b": dict(analyst=0, dev=24, qa=0, opo=0)}


@pytest.fixture
def grouped(planning):  # noqa: F811
    client, db = planning
    for team in ("A", "B"):
        db.add(Team(id=team, name=team, has_subgroups=True))
    db.flush()
    for gid in ("a", "b", "foreign"):
        db.add(TeamSubgroup(id=gid, name=gid, team_id="B" if gid == "foreign" else "A"))
    db.flush()
    for key, gid in [("P", "foreign"), ("F", "foreign"), ("E", "a")]:
        issue = db.get(Issue, key)
        issue.assigned_subgroup_id = issue.effective_subgroup_id = gid
    db.commit()
    return client, db


def listing(client, team="A", **kwargs):
    return client.get(BACKLOG, params=dict(teams=team, year=2027, quarter=1, **kwargs)).json()


def assign(client, groups, previous=("a",)):
    return client.put(GROUPS, json=dict(SCOPE, subgroup_ids=groups, previous=previous))


def test_no_stage_keeps_own_group_and_filters_missing(grouped):
    client, db = grouped
    db.get(Issue, "E").parent_id = None
    db.get(Issue, "P").team = "A"
    db.get(Issue, "P").assigned_subgroup_id = db.get(Issue, "P").effective_subgroup_id = "b"
    db.commit()
    row = next(r for r in listing(client) if r["jira_key"] == "P")
    assert row["subgroup_id"] == "b" and row["subgroup_ids"] == ["b"]
    assert client.get(BACKLOG + "/stages", params=dict(SCOPE, subgroups="a")).json()["missing"] == []
    assert client.get(BACKLOG + "/stages", params=dict(SCOPE, subgroups="b")).json()["missing"][0]["subgroup_ids"] == ["b"]


def test_project_and_stage_filtered_together(grouped):
    client, _ = grouped
    assert listing(client, subgroups="b") == []
    assert listing(client, subgroups="__none__") == []
    assert client.get(BACKLOG + "/stages", params=dict(SCOPE, subgroups="b")).json()["items"] == []
    assert assign(client, ["a", "b"]).is_success
    for gid in ["a", "b", "a,b"]:
        [r] = listing(client, subgroups=gid)
        assert r["subgroup_id"] is None and set(r["subgroup_ids"]) == {"a", "b"}
    [r] = listing(client, team="B")
    assert r["subgroup_ids"] == ["foreign"]
    assert assign(client, [], previous=["a"]).status_code == 409
    assert assign(client, [], previous=["a", "b"]).is_success
    assert listing(client, subgroups="a") == []
    assert listing(client, subgroups="__none__")[0]["subgroup_ids"] == []


def test_reject_foreign_groups_duplicate_and_incomplete_hours(grouped):
    client, _ = grouped
    for invalid in [["a", "a"], ["foreign"], ["missing"]]:
        assert assign(client, invalid).status_code == 422
    assert assign(client, ["a", "b"]).is_success
    for split in [None, {"a": HOURS}, dict(PARTS, b=HOURS), {"a": HOURS, "foreign": HOURS}]:
        payload = dict(SCOPE, hours=HOURS, subgroup_hours=split, subgroup_ids=["a", "b"])
        assert client.put(ESTIMATES + "/P", json=payload).status_code == 422
    assert client.put(ESTIMATES + "/P", json=dict(SCOPE, hours=HOURS, subgroup_ids=["a"])).status_code == 409


def test_distribution_freezes_and_stays_one_project(grouped):
    client, _ = grouped
    assert assign(client, ["a", "b"]).is_success
    url = SCENARIOS + "/one"
    [row] = client.get(url + "/allocations").json()
    assert client.patch(url + "/allocations/" + row["id"], json={"included": True}).is_success
    assert client.post(url + "/approve").status_code == 409
    scope = dict(SCOPE, scenario="one")
    result = client.put(ESTIMATES + "/P", json=dict(scope, hours=HOURS, subgroup_hours=PARTS, subgroup_ids=["a", "b"]))
    assert result.is_success, result.text
    assert client.get(ESTIMATES, params=scope).json()["P"]["subgroup_hours"] == PARTS
    assert client.post(url + "/approve").is_success
    assert assign(client, ["b"], ["a", "b"]).is_success
    assert listing(client)[0]["subgroup_ids"] == ["b"]
    [row] = listing(client, view="quarterly", subgroups="a")
    assert row["estimate_hours"] == 46 and row["subgroup_hours"] == PARTS
    assert listing(client, view="quarterly", subgroups="a,b")[0]["estimate_hours"] == 70
    assert set(row["subgroup_ids"]) == {"a", "b"}
    assert listing(client, team="A,B", view="quarterly", subgroups="b")[0]["estimate_hours"] == 24
    assert client.get(ESTIMATES, params=scope).json()["P"]["subgroup_hours"] == PARTS


def test_legacy_snapshot_without_group_and_new_draft_do_not_mix(grouped):
    from app.models import ScenarioAllocationSnapshot

    client, db = grouped
    url = SCENARIOS + "/one"
    [row] = client.get(url + "/allocations").json()
    assert client.patch(url + "/allocations/" + row["id"], json={"included": True}).is_success
    assert client.post(url + "/approve").is_success
    snapshot = db.query(ScenarioAllocationSnapshot).one()
    snapshot.project_people = {"subgroup_id": None, "assignee_display_name": "Аналитик"}
    db.commit()
    assert assign(client, ["b"]).is_success
    [old] = client.get(url + "/allocations").json()
    assert old["subgroup_ids"] == ["a"]
    assert old["assignee_display_name"] == "Аналитик"
    assert listing(client, view="quarterly", subgroups="a")[0]["subgroup_ids"] == ["a"]
    assert listing(client, view="quarterly", subgroups="b") == []
    assert listing(client)[0]["subgroup_ids"] == ["b"]


def test_composition_change_keeps_totals_and_invalidates_old_split(grouped):
    client, _ = grouped
    assert assign(client, ["a", "b"]).is_success
    body = dict(SCOPE, subgroup_ids=["a", "b"], hours=HOURS, subgroup_hours=PARTS)
    saved = client.put(ESTIMATES + "/P", json=body).json()
    assert assign(client, ["a"], ["b", "a"]).is_success
    assert assign(client, ["a", "b"]).is_success
    latest = client.get(ESTIMATES, params=SCOPE).json()["P"]
    assert "subgroup_hours" not in latest and latest["version"] != saved["version"]
    assert {k: latest[k] for k in HOURS} == HOURS
    assert client.put(ESTIMATES + "/P", json=dict(body, version=saved["version"])).status_code == 409


def test_archived_legacy_work_does_not_detach_from_project(grouped):
    from datetime import datetime
    from app.models import BacklogItem

    client, db = grouped
    db.get(Issue, "E").issue_type = "ИТ-задача"
    for key in ["P", "E"]:
        db.get(BacklogItem, key).archived_at = datetime(2026, 12, 1)
    db.commit()
    [project] = listing(client, view="archived", subgroups="a")
    assert project["jira_key"] == "P" and project["subgroup_ids"] == ["a"]
    assert [c["key"] for c in project["children"]] == ["E"]
    assert listing(client, view="archived", subgroups="__none__") == []


def test_unselected_legacy_project_does_not_export_global_jira_hours(grouped):
    from app.models import PlanningScenario, ScenarioAllocation
    from app.services.allocation_estimates import effective_estimate_hours
    from app.services.planning_candidates import export_rows

    client, db = grouped
    plan = db.get(PlanningScenario, "one")
    plan.status = "approved"
    row = ScenarioAllocation(backlog_item_id="P", scenario_id=plan.id, included_flag=False)
    db.add(row)
    db.commit()
    [display] = client.get(SCENARIOS + "/one/allocations").json()
    assert display["estimate_analyst_hours"] is None
    [export] = export_rows(db, plan, [row])
    assert sum(effective_estimate_hours(export).values()) == 0
    assert row.backlog_item.estimate_analyst_hours == 500
