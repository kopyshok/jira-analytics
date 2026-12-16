"""Отметка одной строки не должна загружать чужой бэклог."""
from unittest.mock import Mock

import pytest
from sqlalchemy import event

from app.main import app
from app.models import BacklogItem, Issue, ScenarioAllocation
from app.models.project_stage import TeamProjectPlanning
from app.services.event_bus import get_event_bus
from tests.test_team_estimates import SCENARIOS
from tests.test_team_estimates import planning  # noqa: F401

URL = SCENARIOS + "/one/allocations"
TAB = "abcdef01" * 4


def test_toggle_does_not_read_other_teams_and_notifies_once(planning):  # noqa: F811
    client, db = planning
    [candidate] = client.get(URL).json()
    db.add(Issue(id="outside", key="OTHER", jira_issue_id="outside", summary="Другая",
                 issue_type="Task", team="X", participating_teams='["X", "Y"]',
                 status="Open", project_id="p"))
    db.flush()
    db.add(BacklogItem(title="Другая", issue_id="outside"))
    db.commit()
    db.expunge_all()
    loaded = set()
    bus = Mock()
    app.dependency_overrides[get_event_bus] = lambda: bus

    def track(_, obj):
        if isinstance(obj, Issue):
            loaded.add(obj.id)

    event.listen(db, "loaded_as_persistent", track)
    try:
        res = client.patch(URL + "/" + candidate["id"], json={"included": True, "tab_id": TAB})
    finally:
        event.remove(db, "loaded_as_persistent", track)
        app.dependency_overrides.pop(get_event_bus)
    assert res.status_code == 200, res.text
    assert res.json()["planned_hours"] == 70
    assert "outside" not in loaded
    bus.publish_nowait.assert_called_once_with({
        "type": "entity_changed", "entities": ["planning", "backlog"],
        "allocation_change": {"scenario_id": "one", "tab_id": TAB},
    })


@pytest.mark.parametrize("reason", ["closed", "not_participating", "excluded", "approved", "approved_stage"])
def test_toggle_still_checks_stale_project(planning, reason):  # noqa: F811
    from app.models import PlanningScenario

    client, db = planning
    [candidate] = client.get(URL).json()
    if reason == "closed":
        db.get(Issue, "P").status_category = "done"
    elif reason == "not_participating":
        db.get(Issue, "P").participating_teams = '["B"]'
    elif reason == "excluded":
        db.add(TeamProjectPlanning(team="A", project_id="P", included=False))
    else:
        db.get(PlanningScenario, "two").status = "approved"
        db.add(ScenarioAllocation(scenario_id="two", backlog_item_id="E" if reason=="approved_stage" else "P",
                                  included_flag=True))
    db.commit()
    assert client.patch(URL + "/" + candidate["id"], json={"included": True}).status_code == 409
    assert not db.get(ScenarioAllocation, candidate["id"]).included_flag


def test_invalid_tab_and_foreign_team_do_not_change_selection(planning):  # noqa: F811
    from app.core.auth_deps import get_current_user
    from app.models import User, UserRole

    client, db = planning
    [candidate] = client.get(URL).json()
    path = URL + "/" + candidate["id"]
    assert client.patch(path, json={"included": True, "tab_id": "invalid"}).status_code == 422
    old = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: User(role=UserRole.manager, default_team="B")
    try:
        assert client.patch(path, json={"included": True, "tab_id": TAB}).status_code == 403
    finally:
        app.dependency_overrides[get_current_user] = old
    assert not db.get(ScenarioAllocation, candidate["id"]).included_flag
