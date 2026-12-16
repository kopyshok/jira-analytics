"""Подбор и утверждение по составу сценария без смены категории задач."""

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app


@pytest.fixture
def client(testclient_db_session):
    app.dependency_overrides[get_db] = lambda: testclient_db_session
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def seeded(testclient_db_session):
    """Seed: project + 3 issues (root rfa, standalone task, child rfa) + backlog items."""
    from app.models import BacklogItem, Issue, Project
    db = testclient_db_session

    proj = Project(id="p1", jira_project_id="j-p1", key="PRJ", name="Test", is_active=True)
    db.add(proj)

    issue_rfa = Issue(
        id="i-rfa", jira_issue_id="j-rfa", key="PRJ-1", summary="Root RFA",
        issue_type="RFA", status="Open", project_id="p1",
        category="initiatives_rfa", assigned_category="initiatives_rfa", parent_id=None,
    )
    issue_qrt = Issue(
        id="i-qrt", jira_issue_id="j-qrt", key="PRJ-2", summary="Standalone",
        issue_type="Task", status="Open", project_id="p1",
        category="initiatives_rfa", assigned_category="initiatives_rfa", parent_id=None,
    )
    issue_child = Issue(
        id="i-child", jira_issue_id="j-child", key="PRJ-3", summary="Child Task",
        issue_type="Task", status="Open", project_id="p1",
        category="initiatives_rfa", assigned_category=None, parent_id="i-rfa",
    )
    # Родитель вне бэклога — его ребёнок остаётся самостоятельным кандидатом.
    issue_outer = Issue(
        id="i-outer", jira_issue_id="j-outer", key="PRJ-4", summary="Outer parent",
        issue_type="RFA", status="Open", project_id="p1",
        category="operations", assigned_category=None, parent_id=None,
    )
    issue_loose = Issue(
        id="i-loose", jira_issue_id="j-loose", key="PRJ-5", summary="Loose Child",
        issue_type="Task", status="Open", project_id="p1",
        category="initiatives_rfa", assigned_category=None, parent_id="i-outer",
    )
    db.add_all([issue_rfa, issue_qrt, issue_child, issue_outer, issue_loose])

    item_rfa = BacklogItem(id="b-rfa", title="Root RFA", issue_id="i-rfa")
    item_qrt = BacklogItem(id="b-qrt", title="Standalone", issue_id="i-qrt")
    item_child = BacklogItem(id="b-child", title="Child Task", issue_id="i-child")
    item_loose = BacklogItem(id="b-loose", title="Loose Child", issue_id="i-loose")
    db.add_all([item_rfa, item_qrt, item_child, item_loose])
    db.commit()


def test_draft_scenario_filters_by_category_only(client, seeded):
    """Вне утверждённых планов самостоятельная задача доступна для выбора."""
    r = client.post("/api/v1/planning/scenarios", json={"name": "Q3", "year": 2026, "quarter": 3})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]

    r = client.get(f"/api/v1/planning/scenarios/{sid}/allocations")
    assert r.status_code == 200, r.text
    allocs = r.json()

    item_ids = [a["backlog_item_id"] for a in allocs]
    assert "b-rfa" in item_ids, "root initiatives_rfa must be shown"
    assert "b-qrt" in item_ids
    assert "b-child" not in item_ids, (
        "родитель планируется «RFA целиком» — его ребёнок отдельным "
        "кандидатом не идёт, иначе часы посчитаются дважды"
    )
    assert "b-loose" in item_ids, (
        "родителя нет в бэклоге — категория решает, а не наличие parent_id"
    )


def test_draft_scenario_excludes_leaf_types(client, testclient_db_session):
    """OS/PMD leaf-типы по HierarchyRule не попадают в сценарии,
    даже если у них категория initiatives_rfa."""
    from app.models import BacklogItem, HierarchyRule, Issue, Project
    db = testclient_db_session

    db.add(Project(id="p-os", jira_project_id="j-os", key="OS", name="OS", is_active=True))
    db.add(
        HierarchyRule(
            id="hr-os-leaf", priority=100, project_key="OS", issue_type=None,
            require_no_parent=False, is_container=False, is_enabled=True,
        )
    )
    db.add(
        Issue(
            id="i-os-1", jira_issue_id="j-os-1", key="OS-80158",
            summary="OS subtask", issue_type="Подзадача", status="Open",
            project_id="p-os", category="initiatives_rfa",
        )
    )
    db.add(BacklogItem(id="b-os-1", title="OS subtask", issue_id="i-os-1"))
    db.commit()

    r = client.post("/api/v1/planning/scenarios", json={"name": "Q3", "year": 2026, "quarter": 3})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]

    r = client.get(f"/api/v1/planning/scenarios/{sid}/allocations")
    assert r.status_code == 200, r.text
    item_ids = [a["backlog_item_id"] for a in r.json()]
    assert "b-os-1" not in item_ids, "OS leaf не должен попадать в сценарий"


def test_stale_leaf_hidden_without_erasing_saved_allocation(client, testclient_db_session):
    """Скрытая строка прежнего плана сохраняет свой порядок и оценки."""
    from app.models import (
        BacklogItem, HierarchyRule, Issue, PlanningScenario,
        Project, ScenarioAllocation,
    )
    db = testclient_db_session

    db.add(Project(id="p-pmd", jira_project_id="j-pmd", key="PMD", name="PMD", is_active=True))
    db.add(
        HierarchyRule(
            id="hr-pmd-leaf", priority=100, project_key="PMD", issue_type=None,
            require_no_parent=False, is_container=False, is_enabled=True,
        )
    )
    db.add(
        Issue(
            id="i-pmd-1", jira_issue_id="j-pmd-1", key="PMD-30919",
            summary="PMD doc", issue_type="Доработка", status="Open",
            project_id="p-pmd", category="initiatives_rfa",
        )
    )
    db.add(BacklogItem(id="b-pmd-1", title="PMD doc", issue_id="i-pmd-1"))
    sc = PlanningScenario(id="sc-stale", name="Q2 Stale", year=2026, quarter=2, status="draft")
    db.add(sc)
    db.add(
        ScenarioAllocation(
            id="sa-stale", scenario_id="sc-stale", backlog_item_id="b-pmd-1",
            included_flag=False, planned_hours=0, sort_order=1.0,
        )
    )
    db.commit()

    r = client.get("/api/v1/planning/scenarios/sc-stale/allocations")
    assert r.status_code == 200, r.text
    item_ids = [a["backlog_item_id"] for a in r.json()]
    assert "b-pmd-1" not in item_ids
    db.expire_all()
    remaining = db.query(ScenarioAllocation).filter_by(scenario_id="sc-stale").count()
    assert remaining == 1
    assert db.get(ScenarioAllocation, "sa-stale").sort_order == 1.0


def test_approved_scenario_shows_included_items_and_hides_unselected_child(client, seeded, testclient_db_session):
    """Выбранные строки остаются, неотмеченный потомок не дублирует выбранную ветку."""
    from app.models import PlanningScenario, ScenarioAllocation
    from app.models.base import generate_uuid
    db = testclient_db_session

    sid = generate_uuid()
    scenario = PlanningScenario(id=sid, name="Q2 Approved", year=2026, quarter=2, status="approved")
    db.add(scenario)
    db.add_all([
        ScenarioAllocation(scenario_id=sid, backlog_item_id="b-rfa", included_flag=True, planned_hours=0),
        ScenarioAllocation(scenario_id=sid, backlog_item_id="b-qrt", included_flag=True, planned_hours=0),
        ScenarioAllocation(scenario_id=sid, backlog_item_id="b-child", included_flag=False, planned_hours=0),
    ])
    db.commit()

    r = client.get(f"/api/v1/planning/scenarios/{sid}/allocations")
    assert r.status_code == 200, r.text
    allocs = r.json()
    item_ids = [a["backlog_item_id"] for a in allocs]
    assert "b-rfa" in item_ids
    assert "b-qrt" in item_ids
    assert "b-child" not in item_ids
    assert db.query(ScenarioAllocation).filter_by(scenario_id=sid).count() == 3


def test_approve_and_revert_keep_included_issue_category(client, seeded, testclient_db_session):
    """Утверждение и возврат не переписывают категории обычной задачи."""
    db = testclient_db_session

    r = client.post("/api/v1/planning/scenarios", json={"name": "Q3", "year": 2026, "quarter": 3})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]

    # Mark b-rfa as included
    allocs_r = client.get(f"/api/v1/planning/scenarios/{sid}/allocations")
    alloc_id = next(a["id"] for a in allocs_r.json() if a["backlog_item_id"] == "b-rfa")
    r = client.patch(f"/api/v1/planning/scenarios/{sid}/allocations/{alloc_id}", json={"included": True})
    assert r.status_code == 200, r.text

    # Approve
    r = client.post(f"/api/v1/planning/scenarios/{sid}/approve")
    assert r.status_code == 200, r.text

    # Сохраняются и ручная категория, и расчётная.
    from app.models import Issue
    db.expire_all()
    issue = db.query(Issue).filter_by(id="i-rfa").one()
    assert issue.assigned_category == issue.category == "initiatives_rfa"
    for action in ("revert-to-draft", "approve"):
        assert client.post(f"/api/v1/planning/scenarios/{sid}/{action}").is_success
        db.expire_all()
        assert issue.assigned_category == issue.category == "initiatives_rfa"


def test_approve_does_not_reclassify_excluded_issues(client, seeded, testclient_db_session):
    """Issues not included (included_flag=False) must NOT be reclassified on approve."""
    db = testclient_db_session

    # Create draft scenario — b-rfa auto-added with included_flag=False
    r = client.post("/api/v1/planning/scenarios", json={"name": "Q3 B", "year": 2026, "quarter": 3})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]

    # Approve WITHOUT marking b-rfa as included
    r = client.post(f"/api/v1/planning/scenarios/{sid}/approve")
    assert r.status_code == 200, r.text

    from app.models import Issue
    db.expire_all()
    issue = db.query(Issue).filter_by(id="i-rfa").one()
    assert issue.category == "initiatives_rfa", "excluded issue must not be reclassified"


def test_standalone_task_cannot_be_approved_twice(client, seeded, testclient_db_session):
    """Отметки двух черновиков не позволяют дважды утвердить одну самостоятельную работу."""
    base = "/api/v1/planning/scenarios"
    plans = []
    for name in ("A", "B", "C"):
        sid = client.post(base, json={"name": name, "year": 2026, "quarter": 3}).json()["id"]
        url = f"{base}/{sid}"
        plans.append(url)
        if name != "C":
            row = next(a for a in client.get(url + "/allocations").json() if a["backlog_item_id"] == "b-qrt")
            assert client.patch(url + "/allocations/" + row["id"], json={"included": True}).is_success
    assert client.post(plans[0] + "/approve").is_success
    assert all(r["backlog_item_id"] != "b-qrt" for r in client.get(plans[2] + "/allocations").json())
    assert client.post(plans[1] + "/approve").status_code == 409
    assert client.post(plans[0] + "/revert-to-draft").is_success
    assert any(r["backlog_item_id"] == "b-qrt" for r in client.get(plans[2] + "/allocations").json())
    assert client.post(plans[1] + "/approve").is_success
