"""Tests for auto color assignment on POST /categories."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.database import Base, get_db
from app.api.endpoints.categories import _AUTO_COLOR_PALETTE
from app.models.category import Category


@pytest.fixture
def db():
    import app.models  # noqa: F401 — register all models
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_create_without_color_gets_auto_color(client):
    resp = client.post("/api/v1/categories", json={"code": "c1", "label": "Cat 1"})
    assert resp.status_code == 201
    color = resp.json()["color"]
    assert color in _AUTO_COLOR_PALETTE


def test_create_with_explicit_color_keeps_it(client):
    resp = client.post(
        "/api/v1/categories",
        json={"code": "c2", "label": "Cat 2", "color": "#123456"},
    )
    assert resp.status_code == 201
    assert resp.json()["color"] == "#123456"


def test_create_strips_alpha_from_8digit_hex(client):
    # ColorPicker отдаёт #RRGGBBAA при прозрачности < 1; колонка хранит #RRGGBB.
    resp = client.post(
        "/api/v1/categories",
        json={"code": "c8", "label": "Cat 8", "color": "#12345680"},
    )
    assert resp.status_code == 201
    assert resp.json()["color"] == "#123456"


def test_update_strips_alpha_from_8digit_hex(client):
    created = client.post(
        "/api/v1/categories",
        json={"code": "c9", "label": "Cat 9", "color": "#000000"},
    )
    cat_id = created.json()["id"]
    resp = client.put(
        f"/api/v1/categories/{cat_id}", json={"color": "#abcdefff"}
    )
    assert resp.status_code == 200
    assert resp.json()["color"] == "#abcdef"


def test_auto_colors_do_not_repeat_until_palette_exhausted(client):
    seen = []
    for i in range(len(_AUTO_COLOR_PALETTE)):
        resp = client.post(
            "/api/v1/categories", json={"code": f"auto{i}", "label": f"Auto {i}"}
        )
        assert resp.status_code == 201
        seen.append(resp.json()["color"])
    assert sorted(seen) == sorted(_AUTO_COLOR_PALETTE)


def test_delete_category_protected_or_in_use(db):
    from app.models import Issue, Project

    db.add_all([Category(code="initiatives_rfa", label="П", color="#111111"),
                Category(code="custom", label="К", color="#222222"),
                Category(code="free", label="С", color="#333333"),
                Project(id="p1", key="P", jira_project_id="jp1", name="P")])
    db.flush()
    db.add(Issue(id="i1", key="P-1", jira_issue_id="j1", summary="s", issue_type="Task",
                 status="Open", project_id="p1", category="custom"))
    db.commit()
    ids = {c.code: c.id for c in db.query(Category)}
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        r = client.delete(f"/api/v1/categories/{ids['initiatives_rfa']}")
        assert r.status_code == 409
        r = client.delete(f"/api/v1/categories/{ids['custom']}")
        assert r.status_code == 409 and "задач 1" in r.json()["detail"]
        assert client.delete(f"/api/v1/categories/{ids['free']}").status_code == 200
    finally:
        app.dependency_overrides.clear()
