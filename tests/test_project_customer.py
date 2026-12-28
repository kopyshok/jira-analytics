"""Заказчик проекта и этапа — из карточки Jira.

Приходит любой синхронизацией, новая строка получает его сразу, смена в Jira
снимает ручной выбор. До правки его читала только кнопка «Обновить с Jira»
и только для строк, которые уже были в списке.
"""
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api.endpoints import backlog as backlog_ep
from app.models import AppSetting, BacklogItem, Issue, Project
from app.models.project_stage import TeamProjectQuarter
from app.services.backlog_service import BacklogService
from app.services.project_people import apply_people, people_for, set_project_person, team_sources
from app.services.sync_service import SyncService, _extract_user_name
from tests.test_sync_service import _make_issue_schema_with_extra

PERIOD = (2027, 1)
FIELD = "customfield_1"
BACKLOG = "initiatives_rfa"


@pytest.fixture
def project(db_session):
    db = db_session
    db.add(AppSetting(key="jira_customer_field_id", value=FIELD))
    db.add(Project(id="pr", jira_project_id="pr", key="T", name="Проекты"))
    db.flush()
    db.add(Issue(id="P", key="P", jira_issue_id="P", project_id="pr", summary="Проект",
                 issue_type="Инициатива", status="Open", team="A", participating_teams='["A"]'))
    db.flush()
    db.add(BacklogItem(id="bi", issue_id="P", title="Проект", customer="Из Jira"))
    db.commit()
    return db


def card(key, customer, issue_type="Инициатива"):
    """Карточка задачи, как её отдаёт Jira."""
    return _make_issue_schema_with_extra(
        jira_id=key, key=key, project_key="T", project_id="pr", issue_type=issue_type,
        extra_fields={FIELD: {"displayName": customer} if customer else None},
    )


def read_card(db, key, customer):
    """Синхронизация прочитала карточку из Jira."""
    issue = db.get(Issue, key)
    SyncService(db, jira_client=MagicMock())._upsert_issue(
        card(key, customer, issue.issue_type), "pr", issue.parent_id)
    db.commit()


def stage(db, key, kind="delivery", customer=None):
    db.add(Issue(id=key, key=key, jira_issue_id=key, project_id="pr", parent_id="P", summary=key,
                 issue_type="Эпик", status="Open", team="A", category=BACKLOG, manual_stage=kind))
    db.flush()
    db.add(BacklogItem(id="b" + key, issue_id=key, title=key, customer=customer))
    db.commit()


def customer(db, team="A"):
    item = db.get(BacklogItem, "bi")
    return people_for(item, team_sources(db, team, [item], period=PERIOD)).customer


def stage_customer(db, key):
    item = db.get(BacklogItem, "b" + key)
    return people_for(item, team_sources(db, "A", [item], period=PERIOD)).customer


def edit(db, value, previous):
    set_project_person(db, db.get(Issue, "P"), "A", PERIOD, "customer", value, previous)
    db.commit()


def test_customer_follows_jira_until_chosen_manually(project):
    db = project
    assert customer(db) == "Из Jira"
    # Правка аналитика создаёт запись команды, заказчик остаётся из Jira.
    set_project_person(db, db.get(Issue, "P"), "A", PERIOD, "assignee_employee_id", None, None)
    db.commit()
    assert customer(db) == "Из Jira"
    read_card(db, "P", "Новый из Jira")
    assert customer(db) == "Новый из Jira"

    edit(db, "Ручной", "Новый из Jira")
    assert customer(db) == "Ручной"
    edit(db, None, "Ручной")
    assert customer(db) == "Новый из Jira"


def test_stale_screen_value_is_rejected(project):
    with pytest.raises(HTTPException) as err:
        edit(project, "Ручной", None)
    assert err.value.status_code == 409


def test_sync_brings_customer_to_project_and_stage(project):
    db = project
    stage(db, "E", customer="Старый")
    # Поле запрашивается у Jira при каждом чтении задач, не только кнопкой.
    assert FIELD in SyncService(db, jira_client=MagicMock())._configured_planned_field_ids()

    read_card(db, "P", "Новый проекта")
    read_card(db, "E", "Новый этапа")
    assert (customer(db), stage_customer(db, "E")) == ("Новый проекта", "Новый этапа")

    # Очистили в Jira — пусто и в сервисе.
    read_card(db, "E", None)
    assert stage_customer(db, "E") is None


def test_new_row_gets_customer_at_once(project):
    db = project
    db.add(Issue(id="N", key="N", jira_issue_id="N", project_id="pr", summary="Новый",
                 issue_type="Инициатива", status="Open", team="A", category=BACKLOG))
    db.commit()
    read_card(db, "N", "Из карточки")
    assert BacklogService(db).sync_from_issue(db.get(Issue, "N")).customer == "Из карточки"


def test_project_started_from_stage_gets_customer(project):
    """Инициатива без своей категории попадает в список через этап команды."""
    db = project
    db.get(BacklogItem, "bi").issue_id = None
    stage(db, "E")
    read_card(db, "P", "Из карточки")
    assert BacklogService(db).sync_from_issue(db.get(Issue, "P")).customer == "Из карточки"


def test_jira_change_drops_manual_choice(project):
    db = project
    stage(db, "E")
    read_card(db, "E", "Из Jira")
    read_card(db, "P", "Из Jira")
    edit(db, "Ручной", "Из Jira")
    apply_people(db, db.get(BacklogItem, "bE"), {"customer": "Ручной"})
    db.commit()

    # Обычная синхронизация без смены в Jira ручной выбор не трогает.
    read_card(db, "P", "Из Jira")
    read_card(db, "E", "Из Jira")
    assert (customer(db), stage_customer(db, "E")) == ("Ручной", "Ручной")

    read_card(db, "P", "Сменили в Jira")
    read_card(db, "E", "Сменили в Jira")
    assert (customer(db), stage_customer(db, "E")) == ("Сменили в Jira", "Сменили в Jira")
    assert db.get(BacklogItem, "bE").customer_manual is False
    assert db.query(TeamProjectQuarter).one().customer is None


def test_cleared_manual_choice_returns_jira_customer(project):
    db = project
    stage(db, "E")
    read_card(db, "E", "Из Jira")
    item = db.get(BacklogItem, "bE")
    apply_people(db, item, {"customer": "Ручной"})
    assert (item.customer, item.customer_manual) == ("Ручной", True)
    apply_people(db, item, {"customer": None})
    assert (item.customer, item.customer_manual) == ("Из Jira", False)
    # Выбрали того же, кто в Jira, — строка следует за Jira.
    apply_people(db, item, {"customer": "Из Jira"})
    assert item.customer_manual is False


def test_discovery_shows_own_customer_else_delivery(project):
    db = project
    stage(db, "D", customer="Заказчик Delivery")
    stage(db, "R", kind="discovery", customer="Заказчик Discovery")
    assert stage_customer(db, "R") == "Заказчик Discovery"
    db.get(BacklogItem, "bR").customer = None
    db.commit()
    assert stage_customer(db, "R") == "Заказчик Delivery"


@pytest.mark.parametrize("team", [None, "Не участвует"])
def test_project_customer_shown_without_own_team(project, team):
    """Несколько команд в шапке или чужая команда: заказчик проекта всё равно виден."""
    assert customer(project, team) == "Из Jira"


def test_customer_untouched_while_field_not_set(project):
    db = project
    db.query(AppSetting).delete()
    db.commit()
    read_card(db, "P", "Не должен прийти")
    assert customer(db) == "Из Jira"


def test_user_field_shapes():
    assert _extract_user_name({FIELD: {"displayName": "Имя", "name": "login"}}, FIELD) == "Имя"
    assert _extract_user_name({FIELD: {"name": "login"}}, FIELD) == "login"
    assert _extract_user_name({FIELD: [{"displayName": "А"}, {"displayName": "Б"}]}, FIELD) == "А, Б"
    assert _extract_user_name({FIELD: None}, FIELD) is None
    assert _extract_user_name({}, None) is None


async def test_refresh_visible_fills_existing_and_new_rows(project, monkeypatch):
    """«Обновить видимые»: и строка из списка, и только что появившаяся
    получают заказчика с первого нажатия."""
    db = project
    for issue in (db.get(Issue, "P"),
                  Issue(id="N", key="N", jira_issue_id="N", project_id="pr", summary="Новый",
                        issue_type="Инициатива", status="Open", team="A")):
        issue.category = issue.assigned_category = BACKLOG
        db.add(issue)
    db.commit()
    cards = {"P": "Сменили в Jira", "N": "Из карточки"}

    class FakeJira:
        get_fields = AsyncMock(return_value=[])
        get_statuses = AsyncMock(return_value=[])

        @classmethod
        def from_db(cls, db):
            return cls()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def iter_issues(self, jql, **_):
            for key, name in cards.items():
                if f'"{key}"' in jql or key in jql:
                    yield card(key, name)

    monkeypatch.setattr(backlog_ep, "JiraClient", FakeJira)
    result = await backlog_ep._perform_refresh(db, None, only_keys=["P", "N"])

    assert (result.jira_refreshed, result.created) == (2, 1)
    assert customer(db) == "Сменили в Jira"
    assert db.query(BacklogItem).filter_by(issue_id="N").one().customer == "Из карточки"
