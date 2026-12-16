"""Тесты CRUD endpoints capacity rules v2:
 - /mandatory-work-types
 - /capacity/role-rules
 - /capacity/employee-overrides
"""

from datetime import date

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.database import Base, get_db
from app.models import (
    BacklogItem,
    Employee,
    MandatoryWorkType,
    Role,
    RoleCapacityRule,
    ScheduledBlock,
    TeamWorkTypeOverride,
)


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def client(db_session):
    def _get_db():
        yield db_session
    app.dependency_overrides[get_db] = _get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _seed_roles(db_session):
    """Роли из миграции 025 — валидация role-rules идёт по этой таблице."""
    for code, label in [
        ("analyst", "Аналитик"),
        ("dev", "Программист"),
        ("qa", "Тестировщик"),
        ("consultant", "Консультант"),
        ("other", "Другое"),
    ]:
        db_session.add(Role(code=code, label=label))
    db_session.commit()


@pytest.fixture
def wt(db_session):
    w = MandatoryWorkType(code="tech_debt", label="Технический долг", is_active=True)
    db_session.add(w)
    db_session.commit()
    return w


@pytest.fixture
def employee(db_session):
    e = Employee(id="emp1", jira_account_id="a1", display_name="Dev",
                 is_active=True, role="dev")
    db_session.add(e)
    db_session.commit()
    return e


# ──────────────────── Mandatory work types ────────────────────

class TestMandatoryWorkTypesCRUD:
    def test_list_empty_then_create(self, client):
        assert client.get("/api/v1/mandatory-work-types").json() == []

        res = client.post("/api/v1/mandatory-work-types", json={
            "code": "organizational", "label": "Орг.",
        })
        assert res.status_code == 201
        body = res.json()
        assert body["code"] == "organizational"
        assert body["is_active"] is True
        assert body["sort_order"] == 0

        res2 = client.get("/api/v1/mandatory-work-types")
        assert len(res2.json()) == 1

    def test_unique_code(self, client):
        client.post("/api/v1/mandatory-work-types", json={"code": "x", "label": "X"})
        res = client.post("/api/v1/mandatory-work-types", json={"code": "x", "label": "Other"})
        assert res.status_code == 409

    def test_patch_label_and_sort(self, client, wt):
        res = client.patch(f"/api/v1/mandatory-work-types/{wt.id}", json={
            "label": "Тех. долг", "sort_order": 5,
        })
        assert res.status_code == 200
        assert res.json()["label"] == "Тех. долг"
        assert res.json()["sort_order"] == 5

    def test_delete_blocked_when_referenced(self, client, wt, db_session):
        db_session.add(RoleCapacityRule(
            year=2026, quarter=1, role="dev",
            work_type_id=wt.id, percent_of_norm=10.0,
        ))
        db_session.commit()

        res = client.delete(f"/api/v1/mandatory-work-types/{wt.id}")
        assert res.status_code == 409
        assert "referenced" in res.json()["detail"]

    @pytest.mark.parametrize("used_by", ["block", "override"])
    def test_delete_blocked_when_used_by_block_or_other_team_task(
        self, client, wt, db_session, used_by
    ):
        """Вид работ у заблокированного периода или выбранный командой у задачи
        другой команды не удаляется: на PostgreSQL это ошибка внешнего ключа."""
        if used_by == "block":
            db_session.add(ScheduledBlock(team="ERP", start_date=date(2026, 10, 5),
                                          end_date=date(2026, 10, 7), reason="Закрытие месяца",
                                          work_type_id=wt.id))
        else:
            item = BacklogItem(title="OS-1")
            db_session.add(item)
            db_session.flush()
            db_session.add(TeamWorkTypeOverride(team="ERP", backlog_item_id=item.id,
                                                work_type_id=wt.id))
        db_session.commit()

        res = client.delete(f"/api/v1/mandatory-work-types/{wt.id}")

        assert res.status_code == 409, res.text
        assert res.json()["detail"] == (
            "Вид работ используется в заблокированных периодах или в выборе вида "
            "у задач других команд"
        )
        db_session.expire_all()
        assert db_session.get(MandatoryWorkType, wt.id) is not None

    def test_delete_ok_when_unused(self, client, wt):
        res = client.delete(f"/api/v1/mandatory-work-types/{wt.id}")
        assert res.status_code == 204

# ──────────────────── Role capacity rules (batch v3) ────────────────────

# ──────────────────── Employee overrides (batch v3) ────────────────────

# ── System work type protection ─────────────────────────────────────────────


def _make_system_wt(db_session, code: str = "other_foreign", label: str = "Прочие / Чужие задачи"):
    wt = MandatoryWorkType(code=code, label=label, is_system=True)
    db_session.add(wt)
    db_session.commit()
    db_session.refresh(wt)
    return wt


def test_delete_system_work_type_forbidden(db_session, client):
    wt = _make_system_wt(db_session)
    resp = client.delete(f"/api/v1/mandatory-work-types/{wt.id}")
    assert resp.status_code == 409
    assert "system" in resp.json()["detail"].lower()


def test_patch_system_work_type_code_forbidden(db_session, client):
    wt = _make_system_wt(db_session, code="sys1", label="Sys 1")
    resp = client.patch(
        f"/api/v1/mandatory-work-types/{wt.id}",
        json={"code": "renamed"},
    )
    assert resp.status_code == 409
    assert "system" in resp.json()["detail"].lower()


def test_patch_system_work_type_label_allowed(db_session, client):
    wt = _make_system_wt(db_session, code="sys2", label="Old label")
    resp = client.patch(
        f"/api/v1/mandatory-work-types/{wt.id}",
        json={"label": "New label"},
    )
    assert resp.status_code == 200
    assert resp.json()["label"] == "New label"
    assert resp.json()["is_system"] is True


def test_list_includes_is_system_field(db_session, client):
    _make_system_wt(db_session, code="sys3")
    resp = client.get("/api/v1/mandatory-work-types")
    assert resp.status_code == 200
    items = resp.json()
    assert len(items) >= 1
    assert all("is_system" in it for it in items)
    sys_row = next(it for it in items if it["code"] == "sys3")
    assert sys_row["is_system"] is True
