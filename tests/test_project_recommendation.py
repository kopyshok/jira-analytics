"""Рекомендация «Проекты» для верхней инициативы."""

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
