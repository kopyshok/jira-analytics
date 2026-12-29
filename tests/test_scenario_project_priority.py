"""Приоритет проекта из строки сценария: общий для команды и квартала."""
from app.models import BacklogItem, PlanningScenario, ResourcePlan, ScenarioAllocation, ScenarioRevision
from tests.test_team_estimates import SCENARIOS, SCOPE, planning  # noqa: F401

BACKLOG = "/api/v1/backlog/projects/P/priority"


def row(client, plan):
    [line] = client.get(f"{SCENARIOS}/{plan}/allocations").json()
    return line


def save(client, plan, priority, previous):
    url = f"{SCENARIOS}/{plan}/allocations/{row(client, plan)['id']}/priority"
    return client.patch(url, json=dict(priority=priority, previous=previous))


def test_draft_row_changes_priority_of_team_quarter(planning):  # noqa: F811
    client, db = planning
    db.add(PlanningScenario(id="next", name="План", team="A", status="draft", year=2027, quarter="Q2"))
    db.commit()
    order = [line["id"] for line in client.get(f"{SCENARIOS}/one/allocations").json()]
    assert save(client, "one", 3, None).json() == {"priority": 3}
    assert [row(client, plan)["priority"] for plan in ("one", "two", "next")] == [3, 3, 3]
    assert [line["id"] for line in client.get(f"{SCENARIOS}/one/allocations").json()] == order
    # Следующий квартал получает свою запись, прежний квартал и другая команда не меняются.
    assert save(client, "next", 7, 3).is_success
    assert client.patch(BACKLOG, json=dict(SCOPE, team="B", priority=1, previous=None)).is_success
    assert [row(client, plan)["priority"] for plan in ("one", "two", "next")] == [3, 3, 7]
    # Тот же приоритет меняют «Целевые задачи»: устаревшее прежнее значение не затирает новое.
    assert client.patch(BACKLOG, json=dict(SCOPE, priority=5, previous=3)).is_success
    assert save(client, "one", 9, 3).status_code == 409
    assert row(client, "two")["priority"] == 5


def test_approved_row_changes_priority_without_new_approval(planning):  # noqa: F811
    client, db = planning
    assert save(client, "one", 3, None).is_success
    url = f"{SCENARIOS}/one/allocations"
    assert client.patch(url + "/" + row(client, "one")["id"], json={"included": True}).is_success
    assert client.post(f"{SCENARIOS}/one/approve").is_success
    # «Целевые задачи» меняют приоритет квартала, утверждённый план хранит свой.
    assert client.patch(BACKLOG, json=dict(SCOPE, priority=8, previous=3)).is_success
    assert row(client, "one")["priority"] == 3
    assert save(client, "one", 6, 8).status_code == 409
    assert save(client, "one", 6, 3).json() == {"priority": 6}
    assert row(client, "one")["priority"] == 6
    assert db.query(ScenarioRevision).filter_by(scenario_id="one").count() == 1
    # Приоритет квартала выровнен с планом: правка из «Целевых задач» сверяется уже с ним.
    assert client.patch(BACKLOG, json=dict(SCOPE, priority=6, previous=6)).is_success
    assert client.post(f"{SCENARIOS}/one/revert-to-draft").is_success
    assert row(client, "one")["priority"] == 6


def test_task_row_keeps_own_priority(planning):  # noqa: F811
    client, db = planning
    db.add(BacklogItem(id="idea", title="Идея", team="A"))
    db.commit()
    line = next(r for r in client.get(f"{SCENARIOS}/one/allocations").json() if r["jira_key"] is None)
    url = f"{SCENARIOS}/one/allocations/{line['id']}/priority"
    assert client.patch(url, json=dict(priority=2, previous=None)).status_code == 409


def test_priority_change_asks_to_recompute_resource_plan(planning):  # noqa: F811
    client, db = planning
    for plan in ("one", "two"):
        url = f"{SCENARIOS}/{plan}/allocations/{row(client, plan)['id']}"
        assert client.patch(url, json={"included": True}).is_success
    assert client.post(f"{SCENARIOS}/one/approve").is_success
    db.add(PlanningScenario(id="b", name="План", team="B", status="draft", year=2027, quarter="Q1"))
    db.flush()
    db.add(ScenarioAllocation(scenario_id="b", backlog_item_id="P", included_flag=True))
    for plan in ("one", "two", "b"):
        db.add(ResourcePlan(id=plan, scenario_id=plan, team="B" if plan == "b" else "A",
                            year=2027, quarter="Q1", status="ready"))
    db.commit()

    def statuses():
        db.expire_all()
        return [db.get(ResourcePlan, plan).status for plan in ("one", "two", "b")]

    # Утверждённый план хранит свой приоритет, другая команда — свой.
    assert client.patch(BACKLOG, json=dict(SCOPE, priority=8, previous=None)).is_success
    assert statuses() == ["ready", "stale", "ready"]
    db.get(ResourcePlan, "two").status = "ready"
    db.commit()
    # Строка утверждённого сценария меняет и его число, и приоритет команды на квартал.
    assert save(client, "one", 2, None).is_success
    assert statuses() == ["stale", "stale", "ready"]


def test_task_priority_change_asks_to_recompute_resource_plan(planning):  # noqa: F811
    client, db = planning
    db.add(BacklogItem(id="idea", title="Идея", team="A", priority=5))
    db.flush()
    db.add(ScenarioAllocation(scenario_id="one", backlog_item_id="idea", included_flag=True))
    db.add(ResourcePlan(id="one", scenario_id="one", team="A", year=2027, quarter="Q1", status="ready"))
    db.commit()
    assert client.patch("/api/v1/backlog/idea", json={"priority": 1}).is_success
    db.expire_all()
    assert db.get(ResourcePlan, "one").status == "stale"
