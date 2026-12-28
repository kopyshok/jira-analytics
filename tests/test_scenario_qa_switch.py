"""Выключатель команды «Тестировщики в сценариях».

Выключен (по умолчанию) — тестировщиков нет ни в сводке ресурса сценария,
ни в посуточной базе, ни в выгрузке; заданные часы внешнего тестировщика
хранятся, но не действуют. Включён — расчёт прежний.
"""

from datetime import date
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.database import get_db
from app.main import app
from app.models import (
    Absence,
    AbsenceReason,
    BacklogItem,
    Employee,
    EmployeeTeam,
    PlanningScenario,
    ProductionCalendarDay,
    Role,
    ScenarioAllocation,
    Team,
)
from app.services.event_bus import get_event_bus
from app.services.resource_base_service import ResourceBaseService, counts_qa
from app.services.scenario_xlsx_export import ScenarioXlsxExporter

TEAM = "QaSwitchTeam"
MONDAYS = (date(2026, 1, 5), date(2026, 1, 12), date(2026, 1, 19))


def _seed(db, *, counted: bool | None, external_qa: float | None = 600.0) -> PlanningScenario:
    """Аналитик, разработчик и тестировщик; три рабочих дня в квартале."""
    for d in MONDAYS:
        db.add(ProductionCalendarDay(date=d, is_workday=True, kind="workday", hours=8.0, source="manual"))
    # Остальные дни квартала — нерабочие, чтобы часы считались руками.
    day = date(2026, 1, 1)
    while day < date(2026, 4, 1):
        if day not in MONDAYS:
            db.add(ProductionCalendarDay(date=day, is_workday=False, kind="weekend", hours=0.0, source="manual"))
        day = date.fromordinal(day.toordinal() + 1)
    for eid, role in (("an-1", "analyst"), ("dev-1", "dev"), ("qa-1", "qa")):
        db.add(Employee(id=eid, jira_account_id=f"jira-{eid}", display_name=f"Employee {eid}",
                        role=role, is_active=True))
        db.add(EmployeeTeam(employee_id=eid, team=TEAM, is_primary=True))
    if counted is not None:
        db.add(Team(name=TEAM, counts_qa=counted))
    scenario = PlanningScenario(id="sc-qa-switch", name="QA switch", quarter="Q1", year=2026,
                                team=TEAM, status="draft", external_qa_hours=external_qa)
    db.add(scenario)
    db.flush()
    return scenario


def test_default_is_not_counted(db_session):
    """Команды нет в реестре или признак не трогали — тестировщики не учитываются."""
    assert counts_qa(db_session, "NoSuchTeam") is False
    assert counts_qa(db_session, None) is False
    db_session.add(Team(name=TEAM))
    db_session.flush()
    assert counts_qa(db_session, TEAM) is False


def test_summary_without_testers(db_session):
    scenario = _seed(db_session, counted=False)
    reason = AbsenceReason(id="ar-qa", code="vac_qa", label="Отпуск", is_planned=True,
                           is_active=True, sort_order=0)
    db_session.add(reason)
    db_session.add(Absence(employee_id="qa-1", start_date=MONDAYS[0], end_date=MONDAYS[0],
                           reason_id=reason.id))
    db_session.flush()

    summary = ResourceBaseService(db_session).compute_summary(scenario)

    assert summary.qa_counted is False
    assert summary.roles == ["analyst", "dev"]
    assert "qa" not in summary.available_by_role
    assert "qa" not in summary.gross_by_role
    assert "qa" not in summary.calendar_gross_by_role
    assert summary.available_total == 48.0  # 2 человека × 3 дня × 8 ч
    assert summary.external_qa_hours is None
    assert summary.absence_days_by_employee == []


def test_summary_with_testers_is_unchanged(db_session):
    scenario = _seed(db_session, counted=True)

    summary = ResourceBaseService(db_session).compute_summary(scenario)

    assert summary.qa_counted is True
    assert summary.roles == ["analyst", "dev", "qa"]
    assert summary.available_by_role["qa"] == 600.0
    assert summary.available_total == 648.0
    assert summary.external_qa_hours == 600.0


def test_base_without_testers(db_session):
    scenario = _seed(db_session, counted=False)

    base = ResourceBaseService(db_session).compute(scenario)

    assert sorted(e.employee_id for e in base.employees) == ["an-1", "dev-1"]
    assert "qa" not in base.role_totals
    assert base.external_qa_hours is None


def test_base_with_testers_is_unchanged(db_session):
    scenario = _seed(db_session, counted=True, external_qa=None)

    base = ResourceBaseService(db_session).compute(scenario)

    assert sorted(e.employee_id for e in base.employees) == ["an-1", "dev-1", "qa-1"]
    assert base.role_totals["qa"] == 24.0


@pytest.fixture
def api(db_session):
    bus = AsyncMock()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_event_bus] = lambda: bus
    try:
        yield TestClient(app), bus
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_event_bus, None)


def test_registry_switch_and_summary_flag_over_api(db_session, api):
    client, bus = api
    scenario = _seed(db_session, counted=None)
    db_session.commit()

    row = next(t for t in client.get("/api/v1/teams/registry").json() if t["name"] == TEAM)
    assert row["counts_qa"] is False
    summary_url = f"/api/v1/planning/scenarios/{scenario.id}/resource-summary"
    assert client.get(summary_url).json()["qa_counted"] is False

    resp = client.patch(f"/api/v1/teams/registry/{TEAM}", json={"counts_qa": True})
    assert resp.status_code == 200
    assert resp.json()["counts_qa"] is True
    assert resp.json()["has_subgroups"] is False
    body = client.get(summary_url).json()
    assert body["qa_counted"] is True
    assert body["available_for_backlog_by_role"]["qa"] == 600.0
    # Открытые сценарии у других пользователей пересчитает событие роутера команд.
    bus.publish.assert_awaited_with({"type": "entity_changed", "entities": ["employees"]})

    # Прежний вызов — только деление на группы — признак тестировщиков не трогает.
    resp = client.patch(f"/api/v1/teams/registry/{TEAM}", json={"has_subgroups": True})
    assert resp.status_code == 200
    assert resp.json() == {**resp.json(), "has_subgroups": True, "counts_qa": True}


def _export_summary_sheet(db, scenario: PlanningScenario):
    for code, label in (("analyst", "Аналитик"), ("dev", "Разработчик"), ("qa", "Тестировщик")):
        db.add(Role(code=code, label=label, color="#1890FF", is_active=True, counts_in_planning=True))
    item = BacklogItem(team=TEAM, title="Задача с тестированием", priority=1, estimate_hours=30,
                       estimate_analyst_hours=10, estimate_dev_hours=10, estimate_qa_hours=10)
    db.add(item)
    db.flush()
    db.add(ScenarioAllocation(scenario_id=scenario.id, backlog_item_id=item.id,
                              included_flag=True, planned_hours=30))
    db.flush()
    wb = load_workbook(BytesIO(ScenarioXlsxExporter(db, scenario.id).build()))
    return wb


def _cell_after(ws, label: str):
    for row in ws.iter_rows():
        for cell in row:
            if cell.value == label:
                return ws.cell(row=cell.row, column=cell.column + 1).value
    raise AssertionError(f"нет ячейки «{label}»")


def _all_text(ws) -> str:
    return " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)


def test_export_follows_switch_off(db_session):
    scenario = _seed(db_session, counted=False)

    wb = _export_summary_sheet(db_session, scenario)
    ws = wb["Сводка"]

    assert _cell_after(ws, "Ёмкость, ч") == 48
    assert _cell_after(ws, "План, ч") == 20  # 10 анализ + 10 разработка, без тестирования
    assert _cell_after(ws, "QA дефицит, ч") == "вне расчёта"
    assert "Тестировщик" not in _all_text(ws)
    assert "тестировщики не учитываются" in _all_text(wb["Справочник"])


def test_export_follows_switch_on(db_session):
    scenario = _seed(db_session, counted=True)

    wb = _export_summary_sheet(db_session, scenario)
    ws = wb["Сводка"]

    assert _cell_after(ws, "Ёмкость, ч") == 648
    assert _cell_after(ws, "План, ч") == 30
    assert _cell_after(ws, "QA дефицит, ч") == 0
    assert "Тестировщик" in _all_text(ws)
    assert 600 in [c.value for row in wb["Справочник"].iter_rows() for c in row]
