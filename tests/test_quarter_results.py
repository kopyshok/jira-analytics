"""Квартальная сдача отдельно от часов, статуса инициативы и других команд."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.auth_deps import get_current_user
from app.database import get_db
from app.main import app
from app.models import AppSetting, BacklogItem, Issue, PlanningScenario, Project, ScenarioAllocation
from app.models.scenario_allocation_snapshot import ScenarioAllocationSnapshot
from app.models.user import UserRole
from app.services import quarter_results
from app.services.analytics_service import AnalyticsService

BASE = "/api/v1/planning/scenarios/plan"
URL = BASE + "/results"
GOAL = "Заказчик может оформить возврат"


@pytest.fixture
def plan(testclient_db_session):
    db = testclient_db_session
    db.add(Project(id="pr", key="T", jira_project_id="jp", name="Test"))
    # Показ результатов включён: без записи в настройках он выключен.
    db.add(AppSetting(key=quarter_results.SETTING_KEY, value="true"))
    db.flush()
    for key, team, kind in [("P", "B", None), ("E", "A", "delivery"), ("F", "A", "delivery"),
                            ("X", "B", "delivery"), ("D", "A", "discovery")]:
        db.add(Issue(id=key, key=key, jira_issue_id=key, summary=key, project_id="pr", team=team,
                     participating_teams='["A","B"]', status="Backlog", status_category="new",
                     issue_type="Эпик" if kind else "Инициатива", parent_id="P" if kind else None,
                     manual_stage=kind, category="initiatives_rfa", assigned_category="initiatives_rfa"))
        db.flush()
    db.add(BacklogItem(id="bi", issue_id="P", title="P"))
    db.add(PlanningScenario(id="plan", name="План", team="A", status="draft", year=2025, quarter="Q1"))
    db.flush()
    db.add(ScenarioAllocation(id="row", scenario_id="plan", backlog_item_id="bi",
                              included_flag=True, planned_hours=70, override_estimate_analyst_hours=70))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app), db
    finally:
        app.dependency_overrides.pop(get_db)


def save(client, ids, goal=GOAL, **extra):
    body = dict(team="A", approved=False, version=None, mode="deliver", goal=goal, ids=ids)
    return client.put(URL + "/row", json={**body, **extra})


@pytest.mark.parametrize("ids", [["E"], ["E", "F"]])
def test_delivery_sufficient_without_comment(plan, ids):
    client, db = plan
    assert save(client, ids, goal="  ").is_success
    row = client.get(URL).json()["row"]
    assert row["mode"] == "deliver" and row["goal"] == "" and row["ids"] == ids
    assert save(client, [], goal="", version=row["version"]).status_code == 422
    assert client.post(BASE + "/approve").is_success
    frozen = db.query(ScenarioAllocationSnapshot).one().quarter_result
    assert frozen["mode"] == "deliver" and frozen["ids"] == ids and frozen["goal"] == ""
    assert client.get(URL).json()["row"]["total"] == len(ids)


def test_late_link_and_partial_result(plan):
    client, db = plan
    db.get(Issue, "E").manual_stage = None
    db.get(Issue, "F").manual_stage = None
    db.commit()
    assert save(client, []).status_code == 200
    assert client.post(BASE + "/approve").status_code == 200
    row = client.get(URL).json()["row"]
    assert row["status"] == "unconfirmed" and [e["id"] for e in row["options"]] == ["D"]
    for key, month, day in [("E", 3, 31), ("F", 4, 1)]:
        epic = db.get(Issue, key)
        epic.manual_stage = "delivery"
        epic.status_category, epic.resolution = "done", "Готово"
        epic.resolved_at = datetime(2025, month, day)
    db.commit()
    row = client.get(URL).json()["row"]
    assert {e["id"] for e in row["options"]} == {"D", "E", "F"}
    auth = dict(approved=True, version=row["version"])
    assert save(client, ["E"], goal="Другая цель", **auth).status_code == 409
    assert save(client, ["E", "F"], **auth).status_code == 200
    assert save(client, ["F"], **auth).status_code == 409
    row = client.get(URL).json()["row"]
    assert row["status"] == "partial" and row["done"] == 1
    assert save(client, ["E"], approved=True, version=row["version"]).status_code == 409
    assert db.query(ScenarioAllocationSnapshot).one().quarter_result["ids"] == []
    assert db.get(ScenarioAllocation, "row").planned_hours == 70
    dash = AnalyticsService(db).get_dashboard_projects(2025, 1, teams=["A"])
    assert dash.projects[0].quarter_results[0]["status"] == "partial"
    assert dash.done == 0
    assert client.post(BASE + "/revert-to-draft").is_success
    assert set(client.get(URL).json()["row"]["ids"]) == {"E", "F"}


def test_team_approval_and_version_guards(plan):
    client, db = plan
    for ids in [["X"], ["P"], ["missing"], ["E", "E"]]:
        assert save(client, ids).status_code in (409, 422)
    assert save(client, [], " ").status_code == 422
    assert save(client, ["E"], team="B").status_code == 409
    assert save(client, ["E"]).is_success
    assert save(client, ["F"]).status_code == 409
    assert client.post(BASE + "/approve", json={"result_versions": {"row": None}}).status_code == 409
    # Смена типа этапа связь не рвёт, потеря типа — рвёт.
    db.get(Issue, "E").manual_stage = "discovery"
    db.commit()
    assert client.get(URL).json()["row"]["status"] == "missed"
    db.get(Issue, "E").manual_stage = None
    db.commit()
    assert client.get(URL).json()["row"]["status"] == "unconfirmed"
    assert client.post(BASE + "/approve").status_code == 409
    old = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.manager, default_team="B")
    try:
        assert client.get(URL).status_code == 403
        assert save(client, ["F"]).status_code == 403
    finally:
        app.dependency_overrides[get_current_user] = old


def test_work_only_and_legacy(plan):
    client, db = plan
    assert client.get(URL).json()["row"]["mode"] == "work"
    assert client.post(BASE + "/approve").is_success
    assert client.get(URL).json()["row"]["status"] == "work"
    a = db.get(ScenarioAllocation, "row")
    a.quarter_result = None
    db.commit()
    assert client.get(URL).json()["row"]["status"] == "legacy"


def test_finished_and_cancelled(plan):
    client, db = plan
    assert save(client, ["E"]).is_success
    assert client.post(BASE + "/approve").is_success
    epic = db.get(Issue, "E")
    epic.status_category, epic.resolution, epic.resolved_at = "done", "Готово", datetime(2025, 1, 1)
    db.commit()
    assert client.get(URL).json()["row"]["status"] == "done"
    epic.resolution = "Отменено"
    db.commit()
    assert client.get(URL).json()["row"]["status"] != "done"


def test_two_teams_share_project_but_not_results(plan):
    client, db = plan
    db.add(PlanningScenario(id="other", name="Ещё план", team="B", status="draft", year=2025, quarter="Q1"))
    db.flush()
    db.add(ScenarioAllocation(id="other-row", scenario_id="other", backlog_item_id="bi",
                              included_flag=True, planned_hours=40))
    db.commit()
    other = BASE.removesuffix("/plan") + "/other"
    assert save(client, ["E"]).is_success
    assert client.post(BASE + "/approve").is_success
    assert client.post(other + "/approve").is_success
    report = AnalyticsService(db).get_dashboard_projects(2025, 1)
    [project] = report.projects
    assert {r["team"]: r["status"] for r in project.quarter_results} == {"A": "missed", "B": "work"}
    old = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role=UserRole.manager, default_team="B")
    try:
        assert client.post(BASE + "/revert-to-draft").status_code == 403
        response = client.get("/api/v1/analytics/dashboard/projects", params={"year": 2025, "quarter": 1})
        [visible] = response.json()["projects"][0]["quarter_results"]
        assert visible["team"] == "B"
    finally:
        app.dependency_overrides[get_current_user] = old


def test_discovery_counts_like_delivery(plan):
    client, db = plan
    assert save(client, ["D", "E"], goal="").is_success
    row = client.get(URL).json()["row"]
    assert {e["id"]: e["kind"] for e in row["options"]} == {"D": "discovery", "E": "delivery", "F": "delivery"}
    assert client.post(BASE + "/approve").is_success
    epic = db.get(Issue, "D")
    epic.status_category, epic.resolution, epic.resolved_at = "done", "Готово", datetime(2025, 2, 1)
    db.commit()
    row = client.get(URL).json()["row"]
    assert (row["status"], row["done"], row["total"]) == ("partial", 1, 2)
    dash = AnalyticsService(db).get_dashboard_projects(2025, 1, teams=["A"])
    assert dash.projects[0].quarter_results[0]["status"] == "partial"


def test_stage_details_and_untyped(plan):
    client, db = plan
    epic = db.get(Issue, "E")
    epic.planned_analyst_hours_jira, epic.planned_dev_hours_manual = 10, 30
    epic.planned_end_date = datetime(2025, 3, 20)
    db.get(Issue, "F").manual_stage = None
    db.commit()
    row = client.get(URL).json()["row"]
    stage = {e["id"]: e for e in row["options"]}
    assert set(stage) == {"D", "E"} and row["untyped"] == 1
    assert (stage["E"]["hours"], stage["E"]["due"]) == (40, "2025-03-20")
    assert (stage["D"]["hours"], stage["D"]["due"]) == (None, None)


def test_set_delivery_after_approval(plan):
    client, db = plan
    assert client.post(BASE + "/approve").is_success
    row = client.get(URL).json()["row"]
    auth = dict(approved=True, version=row["version"])
    assert save(client, [], goal="", **auth).status_code == 422
    assert save(client, ["E"], goal="", **auth).is_success
    row = client.get(URL).json()["row"]
    assert row["mode"] == "deliver" and row["ids"] == ["E"] and row["late"] == date.today().isoformat()
    assert db.query(ScenarioAllocationSnapshot).one().quarter_result["mode"] == "work"
    auth["version"] = row["version"]
    assert save(client, [], goal="", mode="work", **auth).status_code == 409
    assert save(client, ["F"], goal="", **auth).status_code == 409
    assert save(client, ["E", "D"], goal="", **auth).is_success
    assert client.get(URL).json()["row"]["late"] == date.today().isoformat()
    # Новое утверждение принимает сдачу в план: пометка снимается.
    assert client.post(BASE + "/revert-to-draft").is_success
    assert client.post(BASE + "/approve").is_success
    row = client.get(URL).json()["row"]
    assert row["mode"] == "deliver" and not row.get("late")
    # Прежним планам без результата сдачу задним числом не назначаем.
    db.get(ScenarioAllocation, "row").quarter_result = None
    db.commit()
    assert save(client, ["E"], goal="", approved=True, version=None).status_code == 409


def hide(db, monkeypatch):
    """Выключить показ. Отбор строк и расчёт этапов после этого вызывать нельзя."""
    db.query(AppSetting).filter(AppSetting.key == quarter_results.SETTING_KEY).delete()
    db.commit()

    def forbidden(*args, **kwargs):
        raise AssertionError("результаты квартала считаются при выключенном показе")

    monkeypatch.setattr(quarter_results, "_rows", forbidden)
    monkeypatch.setattr(quarter_results, "_stages", forbidden)


def test_hidden_results_are_not_computed_and_marks_survive(plan, monkeypatch):
    client, db = plan
    assert save(client, ["E"]).is_success
    mark = dict(db.get(ScenarioAllocation, "row").quarter_result)
    hide(db, monkeypatch)

    assert client.get("/api/v1/ui-config/quarter-results").json() == {"enabled": False}
    assert client.get(URL).json() == {}
    assert save(client, ["F"], version=mark["version"]).status_code == 409
    # Утверждение без окна сдачи: версий результатов нет, отметка лежит как была.
    assert client.post(BASE + "/approve").is_success
    assert db.get(ScenarioAllocation, "row").quarter_result == mark
    assert db.query(ScenarioAllocationSnapshot).one().quarter_result == mark
    dash = AnalyticsService(db).get_dashboard_projects(2025, 1, teams=["A"])
    assert [p.issue_key for p in dash.projects] == ["P"] and dash.projects[0].quarter_results == []
    # Правка утверждённого сценария и возврат в черновик работают как раньше.
    assert client.patch(BASE, json={"name": "Новое имя"}).is_success
    assert client.post(BASE + "/revert-to-draft").is_success
    assert client.post(BASE + "/approve").is_success
    assert db.get(ScenarioAllocation, "row").quarter_result == mark

    # Включили обратно: прежняя отметка на месте, расчёт снова работает.
    monkeypatch.undo()
    assert client.put("/api/v1/settings/generic",
                      json={"key": quarter_results.SETTING_KEY, "value": "true"}).is_success
    assert client.get("/api/v1/ui-config/quarter-results").json() == {"enabled": True}
    row = client.get(URL).json()["row"]
    assert (row["mode"], row["ids"], row["status"]) == ("deliver", ["E"], "missed")
    dash = AnalyticsService(db).get_dashboard_projects(2025, 1, teams=["A"])
    assert dash.projects[0].quarter_results[0]["status"] == "missed"


def test_plan_approved_while_hidden_has_no_commitments(plan, monkeypatch):
    client, db = plan
    hide(db, monkeypatch)
    # Версии от устаревшей страницы не мешают: при выключенном показе они не сверяются.
    assert client.post(BASE + "/approve", json={"result_versions": {}}).is_success
    assert db.get(ScenarioAllocation, "row").quarter_result is None
    assert db.query(ScenarioAllocationSnapshot).one().quarter_result is None

    monkeypatch.undo()
    db.add(AppSetting(key=quarter_results.SETTING_KEY, value="true"))
    db.commit()
    # Как у прежних планов: сдачу задним числом не назначить, только через новое утверждение.
    assert client.get(URL).json()["row"]["status"] == "legacy"
    assert save(client, ["E"], approved=True).status_code == 409
    assert client.post(BASE + "/revert-to-draft").is_success
    assert client.post(BASE + "/approve").is_success
    assert client.get(URL).json()["row"]["status"] == "work"
