"""Галочка «В план» решает кандидатство во всех местах отбора сценария.

Покрывает тесты из спеки: служебный эпик не в черновике; включение добавляет
его сверх родителя в режиме «целиком»; выключение обычной задачи убирает её
из черновиков и не трогает утверждённые; дочки «по эпикам» с False — не кандидаты.
"""
from datetime import datetime
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models import (
    AppSetting, BacklogItem, HierarchyRule, Issue, PlanningScenario, Project, ScenarioAllocation,
)
from app.services import backlog_service
from app.services.backlog_service import (
    MULTI_TEAM_LOCK_KEY, BacklogService, mode_excluded_backlog_ids, mode_excludes_item,
)
from app.services.event_bus import get_event_bus


@pytest.fixture
def bus():
    return Mock()


@pytest.fixture
def client(testclient_db_session, bus):
    app.dependency_overrides[get_db] = lambda: testclient_db_session
    app.dependency_overrides[get_event_bus] = lambda: bus
    yield TestClient(app)
    app.dependency_overrides.clear()


def _seed_rfa_with_discovery(db) -> dict[str, str]:
    db.add_all([
        HierarchyRule(priority=5, project_key="RFA", issue_type="Эпик", require_no_parent=False,
                      require_parent=True, is_container=False, is_enabled=True, description="svc"),
        HierarchyRule(priority=10, project_key="RFA", issue_type=None, require_no_parent=False,
                      require_parent=False, is_container=True, is_enabled=True),
        Project(id="p-rfa", key="RFA", jira_project_id="jp-rfa", name="RFA"),
    ])
    db.flush()
    db.add_all([
        Issue(id="i-rfa", key="RFA-1", jira_issue_id="j1", summary="RFA", issue_type="RFA",
              status="Open", project_id="p-rfa", category="initiatives_rfa", team="T1"),
        Issue(id="i-disc", key="RFA-2", jira_issue_id="j2", summary="Дискавери", issue_type="Эпик",
              status="Open", project_id="p-rfa", parent_id="i-rfa", category="initiatives_rfa", team="T1"),
    ])
    db.flush()
    svc = BacklogService(db)
    svc.sync_from_issue(db.get(Issue, "i-rfa"))
    svc.sync_from_issue(db.get(Issue, "i-disc"))
    db.commit()
    return {bi.issue_id: bi.id for bi in db.query(BacklogItem).all()}


def _create_scenario(client) -> str:
    r = client.post("/api/v1/planning/scenarios", json={"name": "Q4", "year": 2026, "quarter": 4, "team": "T1"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _alloc_ids(client, sid: str) -> set[str]:
    r = client.get(f"/api/v1/planning/scenarios/{sid}/allocations")
    assert r.status_code == 200, r.text
    return {a["backlog_item_id"] for a in r.json()}


def test_service_epic_off_is_not_candidate(client, testclient_db_session):
    ids = _seed_rfa_with_discovery(testclient_db_session)
    sid = _create_scenario(client)
    got = _alloc_ids(client, sid)
    assert ids["i-rfa"] in got
    assert ids["i-disc"] not in got


def test_service_epic_cannot_duplicate_whole_parent(client, testclient_db_session):
    ids = _seed_rfa_with_discovery(testclient_db_session)
    sid = _create_scenario(client)
    r = client.patch(f"/api/v1/backlog/{ids['i-disc']}/included", json={"included": True})
    assert r.status_code == 200, r.text
    got = _alloc_ids(client, sid)
    assert got == {ids["i-rfa"]}
    # Повторный подбор не добавляет отдельную строку этапа.
    r = client.post(f"/api/v1/planning/scenarios/{sid}/sync-backlog")
    assert r.status_code == 200, r.text
    assert {a["backlog_item_id"] for a in r.json()} == got


def test_turning_regular_item_off_removes_from_drafts_keeps_approved(client, testclient_db_session):
    db = testclient_db_session
    db.add(Project(id="p1", key="PRJ", jira_project_id="jp1", name="Project"))
    db.flush()
    db.add(Issue(id="i-one", key="PRJ-1", jira_issue_id="jx", summary="Инициатива", issue_type="RFA",
                 status="Open", project_id="p1", category="initiatives_rfa", team="T1"))
    db.flush()
    BacklogService(db).sync_from_issue(db.get(Issue, "i-one"))
    db.commit()
    item_id = db.query(BacklogItem.id).filter_by(issue_id="i-one").scalar()
    sid = _create_scenario(client)
    db.add(PlanningScenario(id="s-appr", name="appr", year=2026, quarter="Q3", status="approved", team="T1"))
    db.flush()
    db.add(ScenarioAllocation(scenario_id="s-appr", backlog_item_id=item_id, included_flag=False,
                              planned_hours=0, sort_order=1.0))
    db.commit()

    r = client.patch(f"/api/v1/backlog/{item_id}/included", json={"included": False})
    assert r.status_code == 200, r.text

    assert item_id not in _alloc_ids(client, sid), "self-heal не возвращает выключенную"
    db.expire_all()
    assert db.query(ScenarioAllocation).filter_by(scenario_id="s-appr", backlog_item_id=item_id).count() == 1


def test_by_epics_child_off_is_not_candidate(client, testclient_db_session):
    db = testclient_db_session
    db.add(Project(id="p1", key="PRJ", jira_project_id="jp1", name="Project"))
    db.flush()
    db.add_all([
        Issue(id="i-p", key="PRJ-1", jira_issue_id="jp", summary="RFA", issue_type="RFA",
              status="Open", project_id="p1", category="initiatives_rfa", team="T1"),
        Issue(id="i-c", key="PRJ-2", jira_issue_id="jc", summary="Эпик", issue_type="Epic",
              status="Open", project_id="p1", parent_id="i-p", category="initiatives_rfa", team="T1"),
    ])
    db.add_all([
        BacklogItem(id="bi-p", issue_id="i-p", title="RFA", priority=1),
        BacklogItem(id="bi-c", issue_id="i-c", title="Эпик", priority=2),
    ])
    db.flush()
    db.get(BacklogItem, "bi-p").planning_mode = "by_epics"
    db.commit()
    assert client.patch("/api/v1/backlog/bi-c/included", json={"included": False}).status_code == 200
    sid = _create_scenario(client)
    assert "bi-c" not in _alloc_ids(client, sid)


def test_toggle_publishes_backlog_and_planning(client, testclient_db_session, bus):
    ids = _seed_rfa_with_discovery(testclient_db_session)
    bus.publish_nowait.reset_mock()
    client.patch(f"/api/v1/backlog/{ids['i-disc']}/included", json={"included": True})
    bus.publish_nowait.assert_called_once_with({"type": "entity_changed", "entities": ["backlog", "planning"]})


def test_turning_off_removes_from_draft_immediately(client, testclient_db_session):
    """Без чтения раскладок: PATCH сам снимает задачу из черновиков."""
    ids = _seed_rfa_with_discovery(testclient_db_session)
    sid = _create_scenario(client)
    client.patch(f"/api/v1/backlog/{ids['i-disc']}/included", json={"included": True})
    client.patch(f"/api/v1/backlog/{ids['i-disc']}/included", json={"included": False})
    testclient_db_session.expire_all()
    assert (
        testclient_db_session.query(ScenarioAllocation)
        .filter_by(scenario_id=sid, backlog_item_id=ids["i-disc"])
        .count()
        == 0
    )


def test_multi_team_single_task_cannot_be_switched_on(client, testclient_db_session):
    """Мультикомандную задачу без эпиков в план не вернуть: сначала команды
    заводят свои эпики. Выключить галочку можно.
    """
    db = testclient_db_session
    db.add(Project(id="p1", key="PRJ", jira_project_id="jp1", name="Project"))
    db.flush()
    db.add(Issue(id="i-mt", key="PRJ-9", jira_issue_id="jmt", summary="Мультикоманда", issue_type="RFA",
                 status="Open", project_id="p1", category="initiatives_rfa", team="T1",
                 participating_teams='["T1", "T2"]'))
    db.add(BacklogItem(id="bi-mt", issue_id="i-mt", title="Мультикоманда", priority=1))
    db.commit()
    assert client.patch("/api/v1/backlog/bi-mt/included", json={"included": False}).status_code == 200
    r = client.patch("/api/v1/backlog/bi-mt/included", json={"included": True})
    assert r.status_code == 409, r.text


# --- Скорость галочки: проверка по одной задаче, без перебора всего бэклога ---

def _seed_all_modes(db) -> None:
    """Все сочетания режима группы: целиком, по эпикам, мультикоманда,
    служебный эпик, проект с этапом, одиночная задача, архив, идея без задачи."""
    db.add_all([
        HierarchyRule(priority=5, project_key="RFA", issue_type="Эпик", require_no_parent=False,
                      require_parent=True, is_container=False, is_enabled=True, description="svc"),
        HierarchyRule(priority=10, project_key="RFA", issue_type=None, require_no_parent=False,
                      require_parent=False, is_container=True, is_enabled=True),
        Project(id="p-rfa", key="RFA", jira_project_id="jp-rfa", name="RFA"),
    ])
    db.flush()

    def issue(key, issue_type="RFA", parent=None, teams=None):
        db.add(Issue(id=f"i-{key}", key=f"RFA-{key}", jira_issue_id=f"j-{key}", summary=key,
                     issue_type=issue_type, status="Open", project_id="p-rfa", team="T1",
                     parent_id=f"i-{parent}" if parent else None, category="initiatives_rfa",
                     participating_teams=teams))
        db.flush()
        return BacklogItem(id=f"bi-{key}", issue_id=f"i-{key}", title=key)

    multi = '["T1", "T2"]'
    db.add_all([
        issue("whole"), issue("whole-epic", "Epic", "whole"), issue("whole-disc", "Эпик", "whole"),
        issue("epics-off"), issue("epics-off-epic", "Epic", "epics-off"),
        issue("epics-on"), issue("epics-on-epic", "Epic", "epics-on"),
        issue("multi", teams=multi), issue("multi-epic", "Epic", "multi"),
        issue("multi-single", teams=multi), issue("multi-archived", teams=multi),
        issue("project", "Инициатива", teams=multi), issue("stage", "Эпик", "project"),
        issue("single"), issue("archived-parent"), issue("orphan-epic", "Epic", "archived-parent"),
        BacklogItem(id="bi-idea", title="Идея без задачи", team="T1"),
    ])
    db.flush()
    for item_id, fields in {
        "bi-epics-off": {"planning_mode": "by_epics", "included_in_planning": False},
        "bi-epics-on": {"planning_mode": "by_epics"},
        "bi-multi-archived": {"archived_at": datetime(2026, 1, 1)},
        "bi-archived-parent": {"archived_at": datetime(2026, 1, 1)},
    }.items():
        for name, value in fields.items():
            setattr(db.get(BacklogItem, item_id), name, value)
    db.commit()


@pytest.mark.parametrize("lock", [True, False])
def test_single_item_check_matches_whole_backlog(testclient_db_session, lock):
    """Проверка одной задачи даёт тот же ответ, что отбор по всему бэклогу."""
    db = testclient_db_session
    _seed_all_modes(db)
    if not lock:
        db.add(AppSetting(key=MULTI_TEAM_LOCK_KEY, value="false"))
        db.commit()
    whole = mode_excluded_backlog_ids(db)
    got = {item.id for item in db.query(BacklogItem) if mode_excludes_item(db, item)}
    assert got == whole
    assert {"bi-whole-epic", "bi-epics-off"} <= whole, "набор проверяет оба режима группы"
    assert ("bi-multi-single" in whole) is lock


def test_toggle_does_not_scan_whole_backlog(client, testclient_db_session, monkeypatch):
    """Переключение галочки смотрит задачу и её родителя, а не все целевые задачи."""
    db = testclient_db_session
    _seed_all_modes(db)
    sid = _create_scenario(client)

    def whole_backlog(*_args, **_kwargs):
        raise AssertionError("перебор всего бэклога ради одной галочки")

    groups = backlog_service._mode_groups
    monkeypatch.setattr(backlog_service, "multi_team_backlog_ids", whole_backlog)
    monkeypatch.setattr(backlog_service, "_mode_groups", lambda db, lock, issue_ids=None: (
        whole_backlog() if issue_ids is None else groups(db, lock, issue_ids)))

    for item_id in ("bi-single", "bi-whole-epic", "bi-epics-on", "bi-idea"):
        for included in (False, True):
            r = client.patch(f"/api/v1/backlog/{item_id}/included", json={"included": included})
            assert r.status_code == 200, r.text
    db.expire_all()
    in_draft = {a.backlog_item_id for a in db.query(ScenarioAllocation).filter_by(scenario_id=sid)}
    assert {"bi-single", "bi-epics-on"} <= in_draft, "включённая задача возвращается в черновик"
    assert "bi-whole-epic" not in in_draft, "эпик инициативы «целиком» отдельно не планируется"


def test_toggle_event_names_author_tab(client, testclient_db_session, bus):
    """Вкладка автора узнаёт своё изменение и не перечитывает экран второй раз."""
    ids = _seed_rfa_with_discovery(testclient_db_session)
    bus.publish_nowait.reset_mock()
    tab = "ab" * 16
    client.patch(f"/api/v1/backlog/{ids['i-disc']}/included", json={"included": True, "tab_id": tab})
    bus.publish_nowait.assert_called_once_with(
        {"type": "entity_changed", "entities": ["backlog", "planning"], "tab_id": tab})
