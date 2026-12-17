"""Заказчик проекта — из карточки проекта в Jira, ручной выбор команды главнее."""
import pytest
from fastapi import HTTPException

from app.models import BacklogItem, Issue, Project
from app.services.project_people import people_for, set_project_person, team_sources

PERIOD = (2027, 1)


@pytest.fixture
def project(db_session):
    db = db_session
    db.add(Project(id="pr", jira_project_id="pr", key="T", name="Проекты"))
    db.flush()
    db.add(Issue(id="P", key="P", jira_issue_id="P", project_id="pr", summary="Проект",
                 issue_type="Инициатива", status="Open", team="A", participating_teams='["A"]'))
    db.flush()
    db.add(BacklogItem(id="bi", issue_id="P", title="Проект", customer="Из Jira"))
    db.commit()
    return db


def customer(db):
    item = db.get(BacklogItem, "bi")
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
    db.get(BacklogItem, "bi").customer = "Новый из Jira"
    db.commit()
    assert customer(db) == "Новый из Jira"

    edit(db, "Ручной", "Новый из Jira")
    db.get(BacklogItem, "bi").customer = "Ещё новее"
    db.commit()
    assert customer(db) == "Ручной"

    edit(db, None, "Ручной")
    assert customer(db) == "Ещё новее"


def test_stale_screen_value_is_rejected(project):
    with pytest.raises(HTTPException) as err:
        edit(project, "Ручной", None)
    assert err.value.status_code == 409
