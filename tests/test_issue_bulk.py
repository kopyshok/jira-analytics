"""Tests for /issues/bulk/* endpoints."""

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app


@pytest.fixture
def client(db_session):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_project_recommendation_is_separate_from_saved_category(client, db_session):
    """Верхняя инициатива с пустой либо сомнительной категорией получает подсказку."""
    from app.models import Issue, Project

    project = Project(jira_project_id="rec", key="REC", name="REC")
    db_session.add(project)
    db_session.flush()

    def add(n, **values):
        key = f"REC-{n}"
        data = dict(id=key, key=key, jira_issue_id=key, summary=key, project_id=project.id,
                    issue_type="Инициатива (Финансы)", status="Open", category_verified=False,
                    category="unfilled_worklog", team="A")
        db_session.add(Issue(**{**data, **values}))
        db_session.flush()

    add(1)
    add(2, assigned_category="unfilled_worklog", category_verified=True)
    add(3, issue_type="Initiative", category=None)
    add(4, issue_type="Эпик")
    add(5, status_category="done")
    add(6, status="Отменено")
    add(7, category="support", assigned_category="support")
    add(8, parent_changed=True)
    add(9, category="support")
    # Подтверждённая инициатива остаётся в очереди из-за неподтверждённого потомка.
    add(10, parent_id="REC-2")

    response = client.get("/api/v1/issues/tree/roots", params={"tab": "stack", "teams": "A"})
    assert response.status_code == 200
    rows = {r["key"]: r for r in response.json()["items"]}
    assert {k for k, r in rows.items() if r.get("recommended_category") == "initiatives_rfa"} == {
        "REC-1", "REC-2", "REC-3",
    }
    assert rows["REC-1"]["assigned_category"] is None
    assert rows["REC-2"]["assigned_category"] == "unfilled_worklog"
    assert rows["REC-1"]["category"] == "unfilled_worklog"
    children = client.get("/api/v1/issues/REC-2/children", params={"tab": "stack", "teams": "A"})
    assert children.json()[0]["recommended_category"] is None


def test_project_recommendation_bulk_preview_matches_acceptance(client, db_session):
    from app.models import Issue, Project

    project = Project(jira_project_id="pick", key="PICK", name="PICK")
    db_session.add(project)
    db_session.flush()
    for n, assigned in enumerate([None, "unfilled_worklog"]):
        key = f"PICK-{n}"
        db_session.add(Issue(id=key, key=key, jira_issue_id=key, summary=key,
                             project_id=project.id, issue_type="Initiative", status="Open",
                             category="unfilled_worklog", assigned_category=assigned, team="A"))
    db_session.flush()
    filters = {"filters": {"project_keys": ["PICK"], "only_no_assigned": True}}
    preview = client.post("/api/v1/issues/bulk/preview", json=filters)
    assert [(r["key"], r["category"]) for r in preview.json()["items"]] == [
        ("PICK-0", "initiatives_rfa"),
    ]
    response = client.post("/api/v1/issues/bulk/accept-suggestions", json=filters)
    assert response.json()["applied"] == 1
    assert db_session.get(Issue, "PICK-0").category == "initiatives_rfa"
    assert db_session.get(Issue, "PICK-0").assigned_category == "initiatives_rfa"
    assert db_session.get(Issue, "PICK-1").assigned_category == "unfilled_worklog"


def test_bulk_preview_only_parent_changed(client, db_session):
    from app.models import Project, Issue
    project = Project(jira_project_id="p-bp", key="BP", name="BP")
    db_session.add(project); db_session.flush()
    moved = Issue(jira_issue_id="j-bm", key="BP-1", summary="moved",
                  issue_type="Task", status="Open", project_id=project.id,
                  parent_changed=True, category_context="tech_debt",
                  category_context_key="OLD-1")
    plain = Issue(jira_issue_id="j-bp", key="BP-2", summary="plain",
                  issue_type="Task", status="Open", project_id=project.id)
    db_session.add_all([moved, plain]); db_session.flush()
    resp = client.post("/api/v1/issues/bulk/preview",
                       json={"filters": {"only_parent_changed": True}, "limit": 50})
    assert resp.status_code == 200
    data = resp.json()
    keys = {i["key"] for i in data["items"]}
    assert "BP-1" in keys and "BP-2" not in keys
    assert next(i for i in data["items"] if i["key"] == "BP-1")["parent_changed"] is True


def test_bulk_accept_suggestions_clears_parent_changed(client, db_session):
    """Подтверждение через bulk «принять подсказки» снимает пометку переезда
    и сдвигает точку отсчёта — иначе следующий пересчёт вернёт задачу в стопку."""
    from app.models import Project, Issue
    from app.services.mapping_service import MappingService

    project = Project(jira_project_id="p-as", key="AS", name="AS")
    db_session.add(project); db_session.flush()
    parent = Issue(jira_issue_id="j-asp", key="AS-1", summary="p",
                   issue_type="Epic", status="Open", project_id=project.id,
                   assigned_category="tech_debt")
    db_session.add(parent); db_session.flush()
    issue = Issue(jira_issue_id="j-asi", key="AS-2", summary="c",
                  issue_type="Task", status="Open", project_id=project.id,
                  parent_id=parent.id, category="tech_debt",
                  parent_changed=True, category_verified=False,
                  category_context="meetings", category_context_key="OLD-1")
    db_session.add(issue); db_session.flush()
    iid = issue.id

    resp = client.post("/api/v1/issues/bulk/accept-suggestions",
                       json={"filters": {"only_parent_changed": True}})
    assert resp.status_code == 200

    db_session.expire_all()
    refreshed = db_session.get(Issue, iid)
    assert refreshed.parent_changed is False
    assert refreshed.category_context == "tech_debt"
    # И повторный пересчёт не возвращает пометку обратно.
    MappingService(db_session).recalculate_issues()
    db_session.expire_all()
    assert db_session.get(Issue, iid).parent_changed is False


def test_bulk_cascade_inherit_clears_parent_changed(client, db_session):
    """Каскадное подтверждение тоже снимает пометку переезда у потомков."""
    from app.models import Project, Issue
    from app.services.mapping_service import MappingService

    project = Project(jira_project_id="p-ci", key="CI", name="CI")
    db_session.add(project); db_session.flush()
    anc = Issue(jira_issue_id="j-cia", key="CI-1", summary="anc",
                issue_type="Epic", status="Open", project_id=project.id,
                assigned_category="tech_debt")
    db_session.add(anc); db_session.flush()
    child = Issue(jira_issue_id="j-cic", key="CI-2", summary="ch",
                  issue_type="Task", status="Open", project_id=project.id,
                  parent_id=anc.id, parent_changed=True, category_verified=False,
                  category_context="meetings", category_context_key="OLD-2")
    db_session.add(child); db_session.flush()
    cid = child.id

    resp = client.post("/api/v1/issues/bulk/cascade-inherit",
                       json={"ancestor_ids": [anc.id]})
    assert resp.status_code == 200

    db_session.expire_all()
    refreshed = db_session.get(Issue, cid)
    assert refreshed.parent_changed is False
    assert refreshed.category_context == "tech_debt"
    MappingService(db_session).recalculate_issues()
    db_session.expire_all()
    assert db_session.get(Issue, cid).parent_changed is False
