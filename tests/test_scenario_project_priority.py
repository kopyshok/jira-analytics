"""Приоритет проекта из строки сценария: общий для команды и квартала."""
from app.models import PlanningScenario
from tests.test_team_estimates import SCENARIOS, SCOPE, planning  # noqa: F401

PRIORITY = "/api/v1/backlog/projects/P/priority"


def shown(client, plan):
    [row] = client.get(f"{SCENARIOS}/{plan}/allocations").json()
    return row["priority"]


def test_priority_is_shared_by_drafts_of_team_quarter(planning):  # noqa: F811
    client, db = planning
    db.add(PlanningScenario(id="next", name="План", team="A", status="draft", year=2027, quarter="Q2"))
    db.commit()
    assert client.patch(PRIORITY, json=dict(SCOPE, priority=3, previous=None)).json() == {"priority": 3}
    assert [shown(client, plan) for plan in ("one", "two", "next")] == [3, 3, 3]
    # Следующий квартал получает свою запись, прежний квартал и другая команда не меняются.
    assert client.patch(PRIORITY, json=dict(SCOPE, quarter=2, priority=7, previous=3)).is_success
    assert client.patch(PRIORITY, json=dict(SCOPE, team="B", priority=1, previous=None)).is_success
    assert [shown(client, plan) for plan in ("one", "two", "next")] == [3, 3, 7]
    # Чужая правка: устаревшее прежнее значение не затирает новое.
    assert client.patch(PRIORITY, json=dict(SCOPE, priority=5, previous=1)).status_code == 409
    assert shown(client, "one") == 3


def test_approved_scenario_keeps_priority_of_approval(planning):  # noqa: F811
    client, _ = planning
    assert client.patch(PRIORITY, json=dict(SCOPE, priority=3, previous=None)).is_success
    url = f"{SCENARIOS}/one/allocations"
    [row] = client.get(url).json()
    assert client.patch(url + "/" + row["id"], json={"included": True}).is_success
    assert client.post(f"{SCENARIOS}/one/approve").is_success
    # Приоритет команды на квартал меняется дальше, утверждённый сценарий показывает зафиксированный.
    assert client.patch(PRIORITY, json=dict(SCOPE, priority=9, previous=3)).json() == {"priority": 9}
    assert shown(client, "one") == 3
