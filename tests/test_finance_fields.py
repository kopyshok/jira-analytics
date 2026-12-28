"""Финансовые поля проекта из карточки Jira.

Поле включается выбором поля Jira в настройках, значение приходит
синхронизацией и видно в строке сценария. Смена поля стирает прежние суммы.
"""
from datetime import datetime
from io import BytesIO
from pathlib import Path
from runpy import run_path
from unittest.mock import MagicMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import inspect

from app.database import get_db
from app.main import app
from app.models import AppSetting, BacklogItem, Issue, PlanningScenario, Project, ScenarioAllocation
from app.models.sync_state import SyncState
from app.services.finance_fields import FINANCE_FIELDS, enabled_fields
from app.services.scenario_xlsx_export import ScenarioXlsxExporter
from app.services.sync_service import SyncService
from tests.test_sync_service import _make_issue_schema_with_extra

DEV_COST = "jira_finance_dev_cost_field_id"
PAYBACK = "jira_finance_payback_years_field_id"


def seed_project(db):
    db.add(Project(id="pr", jira_project_id="pr", key="T", name="Проекты"))
    db.flush()
    db.add(Issue(id="P", key="P", jira_issue_id="P", project_id="pr", summary="Проект",
                 issue_type="Инициатива", status="Open"))
    db.commit()


def read_card(db, fields: dict):
    """Синхронизация прочитала карточку проекта из Jira."""
    SyncService(db, jira_client=MagicMock())._upsert_issue(
        _make_issue_schema_with_extra(jira_id="P", key="P", project_key="T", project_id="pr",
                                      issue_type="Инициатива", extra_fields=fields), "pr", None)
    db.commit()


@pytest.fixture
def client(testclient_db_session):
    def _get_db():
        yield testclient_db_session

    app.dependency_overrides[get_db] = _get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_sync_reads_only_chosen_fields(db_session):
    db = db_session
    seed_project(db)
    db.add_all([AppSetting(key=DEV_COST, value="cf_dev"), AppSetting(key=PAYBACK, value="cf_pay")])
    db.commit()

    read_card(db, {"cf_dev": 1500000, "cf_pay": "2,5", "cf_other": 7})

    issue = db.get(Issue, "P")
    assert (issue.finance_dev_cost, issue.finance_payback_years) == (1500000.0, 2.5)
    assert issue.finance_analysis_cost is None

    # Поле очистили в Jira — сумма уходит; поле не выбрано — значение не трогаем.
    issue.finance_analysis_cost = 10.0
    db.commit()
    read_card(db, {"cf_dev": None})
    assert (issue.finance_dev_cost, issue.finance_analysis_cost) == (None, 10.0)


def test_enabled_fields_follow_settings(db_session):
    db = db_session
    assert enabled_fields(db) == []
    db.add_all([AppSetting(key=PAYBACK, value="cf_pay"), AppSetting(key=DEV_COST, value="cf_dev"),
                AppSetting(key="jira_finance_saving_year_field_id", value=" ")])
    db.commit()
    # Порядок показа задан списком полей, а не порядком сохранения.
    assert [f.key for f in enabled_fields(db)] == ["finance_dev_cost", "finance_payback_years"]


def test_changing_field_clears_old_values_and_rereads_issues(client, testclient_db_session):
    db = testclient_db_session
    seed_project(db)
    db.add_all([AppSetting(key=DEV_COST, value="cf_old"),
                SyncState(entity_name="issues", scope="", last_success_at=datetime(2026, 12, 1))])
    issue = db.get(Issue, "P")
    issue.finance_dev_cost, issue.finance_analysis_cost = 100.0, 50.0
    db.commit()

    def save(value):
        response = client.put("/api/v1/settings/generic", json={"key": DEV_COST, "value": value})
        assert response.status_code == 200, response.text
        db.expire_all()
        return db.get(Issue, "P").finance_dev_cost, db.query(SyncState).one().last_success_at

    # То же поле — ничего не трогаем.
    assert save("cf_old") == (100.0, datetime(2026, 12, 1))
    # Другое поле — прежние суммы стёрты, следующий синк перечитает все задачи.
    assert save("cf_new") == (None, None)
    assert db.get(Issue, "P").finance_analysis_cost == 50.0

    issue = db.get(Issue, "P")
    issue.finance_dev_cost = 200.0
    db.query(SyncState).one().last_success_at = datetime(2026, 12, 2)
    db.commit()
    # Выключили — суммы стёрты, перечитывать нечего.
    assert save("") == (None, datetime(2026, 12, 2))


def test_scenario_row_and_column_list(client, testclient_db_session):
    db = testclient_db_session
    seed_project(db)
    issue = db.get(Issue, "P")
    issue.finance_dev_cost, issue.finance_payback_years = 1500000.0, 2.5
    db.add(BacklogItem(id="bi", issue_id="P", title="Проект", team="A"))
    db.add(PlanningScenario(id="sc", name="Q1", year=2027, quarter="Q1", team="A", status="draft"))
    db.flush()
    db.add(ScenarioAllocation(scenario_id="sc", backlog_item_id="bi", included_flag=True))
    db.add(AppSetting(key=DEV_COST, value="cf_dev"))
    db.commit()

    fields = client.get("/api/v1/ui-config/finance-fields")
    assert fields.status_code == 200, fields.text
    assert fields.json() == [{"key": "finance_dev_cost", "label": "Стоимость разработки", "summable": True}]

    rows = client.get("/api/v1/planning/scenarios/sc/allocations")
    assert rows.status_code == 200, rows.text
    assert rows.json()[0]["finance"] == {"finance_dev_cost": 1500000.0, "finance_payback_years": 2.5}


def test_migration_adds_only_missing_columns(db_session):
    db = db_session
    script = run_path(str(Path(__file__).parents[1] / "alembic/versions/fn01_issue_finance_fields.py"))
    for _ in range(2):
        with Operations.context(MigrationContext.configure(db.connection())):
            script["upgrade"]()
    columns = {c["name"] for c in inspect(db.connection()).get_columns("issues")}
    assert {f.key for f in FINANCE_FIELDS} <= columns
    assert set(script["COLUMNS"]) == {f.key for f in FINANCE_FIELDS}


def test_export_has_finance_columns_in_both_tables(db_session):
    db = db_session
    seed_project(db)
    for key, title, included, cost, payback in (
        ("P", "Вошёл", True, 1500000.0, 2.5), ("P2", "Тоже вошёл", True, 500000.5, 4.0),
        ("P3", "Без суммы", True, None, None), ("P4", "Не вошёл", False, 300000.0, 1.0),
    ):
        if key != "P":
            # Невошедший проект попадает в выгрузку только кандидатом команды;
            # обычной задаче для этого хватает своей команды.
            db.add(Issue(id=key, key=key, jira_issue_id=key, project_id="pr", summary=title,
                         issue_type="Инициатива" if included else "Task", status="Open", team="A"))
            db.flush()
        issue = db.get(Issue, key)
        issue.finance_dev_cost, issue.finance_payback_years = cost, payback
        # Выключенное поле в выгрузку не попадает, даже если значение осталось.
        issue.finance_analysis_cost = 999.0
        db.add(BacklogItem(id="b" + key, issue_id=key, title=title, team="A", estimate_dev_hours=10))
    db.add(PlanningScenario(id="sc", name="Q1", year=2027, quarter="Q1", team="A", status="draft"))
    db.flush()
    for key, included in (("P", True), ("P2", True), ("P3", True), ("P4", False)):
        db.add(ScenarioAllocation(scenario_id="sc", backlog_item_id="b" + key, included_flag=included))
    db.add_all([AppSetting(key=DEV_COST, value="cf_dev"), AppSetting(key=PAYBACK, value="cf_pay")])
    db.commit()

    wb = load_workbook(BytesIO(ScenarioXlsxExporter(db, "sc").build()))
    assert wb.sheetnames == ["Сводка", "Вошло и не вошло", "Справочник"]
    ws = wb["Вошло и не вошло"]
    rows = list(ws.values)
    headers = list(rows[1])
    # Финансовые колонки — после часов, перед текстовыми.
    assert headers[9:13] == ["План, ч", "Стоимость разработки", "Окупаемость проекта, год", "Цели"]
    assert "Стоимость анализа" not in headers
    cost, payback = headers.index("Стоимость разработки"), headers.index("Окупаемость проекта, год")
    # Целая сумма без висящей запятой («1 500 000,00», а не «1 500 000,»).
    assert (ws.cell(3, cost + 1).number_format, ws.cell(3, payback + 1).number_format) == ("#,##0.00", "0.0#")

    by_title = {row[1]: row for row in rows if row[1]}
    assert (by_title["Вошёл"][cost], by_title["Вошёл"][payback]) == (1500000, 2.5)
    assert by_title["Без суммы"][cost] is None
    assert by_title["Не вошёл"][cost] == 300000

    totals = [row for row in rows if str(row[0]).startswith("Σ")]
    assert [t[0] for t in totals] == ["Σ ИТОГО (3 задач)", "Σ ИТОГО (1 задач не вошло)"]
    # Стоимость складывается, срок окупаемости — нет.
    assert [t[cost] for t in totals] == [2000000.5, 300000]
    assert [t[payback] for t in totals] == [None, None]
    # Шапка второй таблицы та же.
    assert list(rows[rows.index(totals[0]) + 3]) == headers
