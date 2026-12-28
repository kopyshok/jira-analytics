"""Часы управления, распределённые на эпики: не факт проекта, показываются отдельно."""
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func

from app.database import get_db
from app.main import app
from app.models import (
    AppSetting, Category, Employee, EmployeeTeam, Issue, MandatoryWorkType, Project, Worklog,
)
from app.services import mgmt_hours
from app.services.hours_breakdown_service import HoursBreakdownService
from app.services.kpi.conditions import ConditionSet
from app.services.kpi.kpi_service import worklog_rows
from app.services.kpi.settings import read_kpi_settings
from app.services.plan_common import role_breakdown, subtree_ids
from app.services.projects_service import ProjectsService
from app.services.stage_rules import worklog_category

PHRASE = "распределение управленческих часов"
MARK = f"MGMT 2026-12: {PHRASE}"

# (задача, дата, часы, комментарий): что из этого часы управления при правиле
# «на эпике или инициативе, с 01.11.2026, с фразой» — последний столбец.
LOGS = [
    ("T-3", datetime(2026, 12, 2), 10, "доработка", False),   # обычная работа в задаче
    ("T-2", datetime(2026, 12, 1), 8, MARK, True),            # распределение на эпик
    ("T-2", datetime(2026, 12, 3), 3, None, False),           # на эпик, без комментария
    ("T-2", datetime(2026, 10, 15), 5, MARK, False),          # на эпик, но раньше даты
    ("T-3", datetime(2026, 12, 4), 2, MARK, False),           # фраза в обычной задаче
    ("T-1", datetime(2026, 12, 5), 4, MARK, True),            # распределение на инициативу
]
MGMT = sum(h for *_, h, _c, flag in LOGS if flag)       # 12
FACT = sum(h for *_, h, _c, flag in LOGS if not flag)   # 20


def set_rule(db, start="2026-11-01", phrase=PHRASE):
    for key, value in ((mgmt_hours.KEY_FROM, start), (mgmt_hours.KEY_PHRASE, phrase)):
        row = db.query(AppSetting).filter_by(key=key).one_or_none() or AppSetting(key=key)
        row.value = value
        db.add(row)
    db.commit()


@pytest.fixture
def data(testclient_db_session):
    db = testclient_db_session
    db.add(Project(id="p", key="T", jira_project_id="jp", name="Test"))
    db.add(Employee(id="lead", jira_account_id="acc", display_name="Руководитель", role="analyst", team="A"))
    db.add(EmployeeTeam(employee_id="lead", team="A", is_primary=True))
    db.flush()
    for n, kind, parent in ((1, "Инициатива (Финансы)", None), (2, "Эпик", "T-1"), (3, "Задача", "T-2")):
        key = f"T-{n}"
        db.add(Issue(id=key, key=key, summary=key, status="В работе", project_id="p",
                     jira_issue_id=str(n), issue_type=kind, team="A", parent_id=parent,
                     category="initiatives_rfa", assigned_category="initiatives_rfa"))
        db.flush()
    for n, (issue, day, hours, comment, _flag) in enumerate(LOGS):
        db.add(Worklog(jira_worklog_id=str(n), started_at=day, jira_created_at=datetime(2026, 12, 24),
                       issue_id=issue, employee_id="lead", hours=hours,
                       time_spent_seconds=hours * 3600, comment_text=comment))
    db.commit()
    set_rule(db)
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app), db
    finally:
        app.dependency_overrides.pop(get_db)


def hours(db, clause):
    return db.query(func.coalesce(func.sum(Worklog.hours), 0.0)).filter(clause).scalar()


def test_rule_splits_hours_without_losing_any(data):
    _, db = data
    assert hours(db, mgmt_hours.is_mgmt(db)) == MGMT
    # Списание без комментария не должно выпасть из факта из-за сравнения с пустотой.
    assert hours(db, mgmt_hours.not_mgmt(db)) == FACT


@pytest.mark.parametrize("start,phrase,expected", [
    ("2026-11-01", PHRASE, 12),   # оба условия вместе
    ("2026-11-01", "", 15),       # только дата: любое списание на эпик или инициативу
    ("", PHRASE, 17),             # только фраза: включая октябрьское
    ("", "", 0),                  # оба пустые — правило выключено
    ("мусор", "", 0),             # нечитаемая дата не превращается в «за всю историю»
])
def test_rule_settings(data, start, phrase, expected):
    _, db = data
    set_rule(db, start, phrase)
    assert hours(db, mgmt_hours.is_mgmt(db)) == expected
    assert hours(db, mgmt_hours.not_mgmt(db)) == MGMT + FACT - expected


def test_project_card_and_list(data):
    _, db = data
    detail = ProjectsService(db).get_project_detail("T-1")
    assert detail.total_hours == FACT
    assert detail.mgmt_hours == MGMT
    assert sum(e.hours for e in detail.employees) == FACT
    assert dict(detail.issue_hours_by_key) == {"T-2": 8, "T-3": 12}
    (row,) = [p for p in ProjectsService(db).list_projects() if p.key == "T-1"]
    assert row.total_hours == FACT


def test_plan_fact_by_role(data):
    _, db = data
    bd = role_breakdown(db, [], ["T-1"], subtree_ids(db, ["T-1"]), date(2026, 12, 31), {"lead"})["T-1"]
    assert sum(bd["fact"].values()) + bd["info"] == FACT
    assert bd["mgmt"] == MGMT


def test_stage_hours(data):
    client, _ = data
    (stage,) = client.get("/api/v1/backlog/stages", params={"team": "A"}).json()["items"]
    assert (stage["key"], stage["hours"], stage["mgmt_hours"]) == ("T-2", 20, 8)


def test_plan_view_and_children(data):
    client, _ = data
    plan = client.get("/api/v1/projects/T-1/plan", params={"year": 2026, "quarter": 4}).json()
    assert plan["total_fact"] + plan["external_hours"] == FACT
    assert plan["mgmt_hours"] == MGMT
    (child,) = plan["children"]
    assert (child["key"], child["hours"], child["mgmt_hours"]) == ("T-2", 20, 8)


def test_scenario_past_fact(data):
    _, db = data
    past = HoursBreakdownService(db).calculate("T-1", 2027, 1)["fact_past"]
    assert past["analyst"] == FACT


def test_report_category(data):
    _, db = data
    db.add(Category(code=mgmt_hours.CATEGORY, label="Управление (распределено)"))
    db.commit()
    category = worklog_category(db)
    rows = dict(db.query(category, func.sum(Worklog.hours)).join(Issue, Issue.id == Worklog.issue_id)
                .group_by(category).all())
    assert rows == {mgmt_hours.CATEGORY: MGMT, "initiatives_rfa": FACT}


def test_kpi_timeliness_skips_redistribution(data):
    _, db = data
    rows = worklog_rows(db, ConditionSet(unit="worklogs"), "acc",
                        [(date(2026, 10, 1), date(2026, 12, 31))], None, read_kpi_settings(db))
    assert sum(w.hours for w in rows) == FACT


def test_settings_endpoint(data):
    client, db = data
    url = "/api/v1/settings/mgmt-hours"
    assert client.get(url).json() == {"start": "2026-11-01", "phrase": PHRASE}
    assert client.put(url, json={"start": "не дата", "phrase": ""}).status_code == 422
    assert client.put(url, json={"start": None, "phrase": "  "}).json() == {"start": None, "phrase": ""}
    assert not mgmt_hours.read_rule(db).enabled
    assert ProjectsService(db).get_project_detail("T-1").total_hours == MGMT + FACT


def report_category_hours(client, **params):
    """Часы категории «Управление (распределено)» в отчёте Аналитики."""
    body = client.get("/api/v1/analytics/report", params={"year": 2026, "quarter": 4, **params}).json()
    return sum(
        cat["totals"]["fact_hours"]
        for team in body["teams"] for role in team["roles"] for emp in role["employees"]
        for wt in emp["work_types"] for cat in wt["categories"]
        if cat["category_code"] == mgmt_hours.CATEGORY
    )


def test_separate_report(data):
    client, db = data
    url, period = "/api/v1/analytics/mgmt-hours", {"start": "2026-10-01", "end": "2026-12-31"}
    body = client.get(url, params=period).json()
    assert body["enabled"] and body["total_hours"] == MGMT
    assert [(r["project_key"], r["epic_key"], r["employee"], r["hours"]) for r in body["rows"]] == [
        ("T-1", None, "Руководитель", 4),    # списание на самой инициативе: эпика нет
        ("T-1", "T-2", "Руководитель", 8),
    ]
    assert client.get(url, params={**period, "teams": "A"}).json()["total_hours"] == MGMT
    assert client.get(url, params={**period, "teams": "B"}).json()["rows"] == []
    assert client.get(url, params={"start": "2026-12-02", "end": "2026-12-31"}).json()["total_hours"] == 4

    from io import BytesIO
    from openpyxl import load_workbook
    sheet = load_workbook(BytesIO(client.get(f"{url}/export.xlsx", params=period).content)).active
    assert [c.value for c in sheet[sheet.max_row]] == ["Итого", None, None, None, MGMT]
    assert sheet.max_row == 2 + 2 + 1   # заголовок, шапка, две строки, итог


def test_analytics_report_matches_separate_report(data):
    """Эпик исключён из анализа или чужой — часы управления всё равно в своей категории."""
    client, db = data
    db.add(Category(code=mgmt_hours.CATEGORY, label="Управление (распределено)"))
    if not db.query(MandatoryWorkType).filter_by(code="other_foreign").first():
        db.add(MandatoryWorkType(code="other_foreign", label="Чужие задачи"))
    db.query(Issue).filter(Issue.id == "T-2").update(
        {"include_in_analysis": False, "team": "B", "assigned_category": None})
    db.commit()
    assert report_category_hours(client, teams="A") == MGMT


def test_migration_seeds_once_and_keeps_admin_choice(db_session):
    """Обновление заводит категорию и стартовое правило, но не перетирает сделанное в настройках."""
    from pathlib import Path
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    db = db_session
    script = run_path(str(Path(__file__).parents[1] / "alembic/versions/mh01_mgmt_hours.py"))

    def run(step):
        with Operations.context(MigrationContext.configure(db.connection())):
            script[step]()
        db.expire_all()

    db.add(MandatoryWorkType(id="wt", code="management_admin", label="Руководство и администрирование"))
    db.add(AppSetting(key=mgmt_hours.KEY_PHRASE, value=""))   # администратор фразу уже очистил
    db.flush()
    run("upgrade")
    run("upgrade")
    (category,) = db.query(Category).filter_by(code=mgmt_hours.CATEGORY).all()
    assert (category.label, category.work_type_id, category.is_system) == ("Управление (распределено)", "wt", True)
    assert mgmt_hours.read_rule(db) == mgmt_hours.Rule(start=date(2026, 11, 1), phrase="")
    run("downgrade")
    assert db.query(Category).filter_by(code=mgmt_hours.CATEGORY).count() == 0
    assert not mgmt_hours.read_rule(db).enabled


def test_screens_work_with_rule_off(data):
    """Оба условия пустые: всё на эпиках — снова факт проекта, ни один экран не падает."""
    client, db = data
    set_rule(db, "", "")
    total = MGMT + FACT
    assert hours(db, mgmt_hours.not_mgmt(db)) == total
    plan = client.get("/api/v1/projects/T-1/plan", params={"year": 2026, "quarter": 4}).json()
    assert (plan["total_fact"] + plan["external_hours"], plan["mgmt_hours"]) == (total, 0)
    assert [(c["hours"], c["mgmt_hours"]) for c in plan["children"]] == [(total - 4, 0)]
    (stage,) = client.get("/api/v1/backlog/stages", params={"team": "A"}).json()["items"]
    assert (stage["hours"], stage["mgmt_hours"]) == (total - 4, 0)
    assert client.get("/api/v1/projects/T-1").json()["total_hours"] == total
    assert HoursBreakdownService(db).calculate("T-1", 2027, 1)["fact_past"]["analyst"] == total
    report = client.get("/api/v1/analytics/mgmt-hours", params={"start": "2026-10-01", "end": "2026-12-31"}).json()
    assert report == {"enabled": False, "total_hours": 0, "rows": []}
    assert report_category_hours(client, teams="A") == 0
    assert client.get("/api/v1/analytics/dashboard/categories", params={"year": 2026, "quarter": 4}).status_code == 200
    assert client.get("/api/v1/analytics/dashboard/norm-work", params={"year": 2026, "quarter": 4}).status_code == 200
    assert client.get("/api/v1/analytics/dashboard/projects", params={"year": 2026, "quarter": 4}).status_code == 200
