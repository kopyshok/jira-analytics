"""Tests for ScenarioXlsxExporter — 3-sheet «Бухгалтерия» layout."""

from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.models import (
    BacklogItem, Employee, EmployeeTeam, MandatoryWorkType,
    PlanningScenario, ScenarioAllocation, Role, Team,
)
from app.services.scenario_xlsx_export import ScenarioXlsxExporter


ROWS = "Вошло и не вошло"
EXPECTED_SHEETS = ["Сводка", ROWS, "Справочник"]


def _row_of(ws, text: str) -> int:
    """Строка листа, в первой ячейке которой начинается ``text``."""
    return next(r for r in range(1, ws.max_row + 1)
                if str(ws.cell(row=r, column=1).value or "").startswith(text))


@pytest.fixture
def minimal_scenario(db_session):
    """Минимальный сценарий: команда, два сотрудника, две задачи (одна вошла, одна нет)."""
    db_session.add_all([
        Role(code="dev", label="Разработчик", color="#1890FF",
             is_active=True, counts_in_planning=True),
        Role(code="analyst", label="Аналитик", color="#722ED1",
             is_active=True, counts_in_planning=True),
        MandatoryWorkType(code="org", label="Орг. вопросы",
                          is_active=True, subtracts_from_pool=True),
    ])
    db_session.flush()

    dave = Employee(
        jira_account_id="d1", display_name="Dave", role="dev", is_active=True,
    )
    alice = Employee(
        jira_account_id="a1", display_name="Alice", role="analyst", is_active=True,
    )
    db_session.add_all([dave, alice])
    db_session.flush()
    db_session.add_all([
        EmployeeTeam(employee_id=dave.id, team="Alpha", is_primary=True),
        EmployeeTeam(employee_id=alice.id, team="Alpha", is_primary=True),
    ])

    item_in = BacklogItem(
        team="Alpha",
        title="Build feature", priority=1,
        estimate_hours=80, estimate_dev_hours=80,
    )
    item_out = BacklogItem(
        title="Skipped feature", priority=5, team="Alpha",
        estimate_hours=200, estimate_dev_hours=200,
    )
    db_session.add_all([item_in, item_out])
    db_session.flush()

    scenario = PlanningScenario(
        name="Q2 2026 Alpha Base", year=2026, quarter="Q2",
        team="Alpha", status="draft",
    )
    # Команда учитывает тестировщиков; выключенный учёт — tests/test_scenario_qa_switch.py.
    db_session.add(Team(name="Alpha", counts_qa=True))
    db_session.add(scenario)
    db_session.flush()

    db_session.add_all([
        ScenarioAllocation(
            scenario_id=scenario.id, backlog_item_id=item_in.id,
            included_flag=True, planned_hours=80.0,
        ),
        ScenarioAllocation(
            scenario_id=scenario.id, backlog_item_id=item_out.id,
            included_flag=False, planned_hours=0.0,
        ),
    ])
    db_session.flush()

    class _R:
        pass
    r = _R()
    r.scenario_id = scenario.id
    return r


class TestSummaryHeader:
    def test_title_strip_in_a1(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        a1 = ws.cell(row=1, column=1).value or ""
        assert "Q2 2026 Alpha Base" in a1
        assert "черновик" in a1

    def test_subtitle_in_a2(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        a2 = ws.cell(row=2, column=1).value or ""
        assert "Q2" in a2
        assert "2026" in a2
        assert "Alpha" in a2
        assert "сформировано" in a2.lower()

    def test_summary_section_header_at_a4(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        assert ws.cell(row=4, column=1).value == "СВОДКА"

    def test_summary_metrics_table(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        # Row 5 labels
        assert ws.cell(row=5, column=1).value == "Ёмкость, ч"
        assert ws.cell(row=5, column=3).value == "План, ч"
        assert ws.cell(row=5, column=5).value == "Остаток, ч"
        assert ws.cell(row=5, column=7).value == "Использование"
        # Row 6 labels
        assert ws.cell(row=6, column=1).value == "Включено, шт."
        assert ws.cell(row=6, column=3).value == "Не вошло, шт."
        assert ws.cell(row=6, column=5).value == "QA дефицит, ч"
        assert ws.cell(row=6, column=7).value == "Отсутствия, ч"
        # Counts (row 6 col 2 — included = 1, col 4 — excluded = 1)
        assert ws.cell(row=6, column=2).value == 1
        assert ws.cell(row=6, column=4).value == 1


class TestSummaryByRoleMonths:
    def test_section_header_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        labels = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
        assert any(v and "ПО РОЛЯМ" in str(v) and "МЕСЯЦАМ" in str(v) for v in labels)

    def test_role_table_headers_for_q2(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        header_row = None
        for r in range(1, ws.max_row + 1):
            if ws.cell(row=r, column=1).value == "Роль":
                header_row = r
                break
        assert header_row is not None
        headers = [ws.cell(row=header_row, column=c).value for c in range(1, 9)]
        assert headers == ["Роль", "Апр", "Май", "Июн", "Σ Ёмкость", "План", "Остаток", "% исп."]

    def test_role_row_dev_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        found = False
        for r in range(1, ws.max_row + 1):
            if ws.cell(row=r, column=1).value == "Разработчик":
                found = True
                assert ws.cell(row=r, column=6).value == pytest.approx(80.0)
                break
        assert found

    def test_totals_row_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        labels = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
        assert "ИТОГО" in [str(v) for v in labels if v is not None]


class TestSummaryByEmployee:
    def test_section_header_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        labels = [str(ws.cell(row=r, column=1).value or "") for r in range(1, ws.max_row + 1)]
        assert any("ПО СОТРУДНИКАМ" in lbl for lbl in labels)

    def test_employee_table_headers(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        emp_header_row = None
        for r in range(1, ws.max_row + 1):
            if ws.cell(row=r, column=1).value == "Сотрудник":
                emp_header_row = r
                break
        assert emp_header_row is not None
        headers = [ws.cell(row=emp_header_row, column=c).value for c in range(1, 7)]
        assert headers == [
            "Сотрудник", "Роль", "Норма, ч", "Отсутствия, ч",
            "Доступно, ч", "Дней отсутствия",
        ]

    def test_dave_row_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]
        found = False
        for r in range(1, ws.max_row + 1):
            if ws.cell(row=r, column=1).value == "Dave":
                found = True
                assert ws.cell(row=r, column=2).value == "Разработчик"
                assert (ws.cell(row=r, column=5).value or 0) > 0
                break
        assert found


ROW_HEADERS_EXPECTED = [
    "Ключ Jira", "Название", "Приоритет", "Заказчик",
    "Аналитик, ч", "Разработка, ч", "QA, ч", "ОПЭ, ч",
    "Итого, ч", "План, ч", "Цели", "Аналитик", "Разработчик",
]


class TestIncludedSheet:
    def test_title_strip(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        a1 = ws.cell(row=1, column=1).value or ""
        assert "Q2 2026 Alpha Base" in a1
        assert "Вошло" in a1
        assert "1" in a1  # the count "(1 задач)"

    def test_headers_in_row_2(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        header = [ws.cell(row=2, column=c).value for c in range(1, 14)]
        assert header == ROW_HEADERS_EXPECTED

    def test_data_row_for_build_feature(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        assert ws.cell(row=3, column=2).value == "Build feature"
        assert ws.cell(row=3, column=3).value == 1
        assert ws.cell(row=3, column=6).value == pytest.approx(80.0)
        assert ws.cell(row=3, column=9).value == pytest.approx(80.0)  # Итого
        assert ws.cell(row=3, column=10).value == pytest.approx(80.0)  # План

    def test_totals_row_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        last = _row_of(ws, "Σ ИТОГО (1 задач)")
        assert last == 4
        assert ws.cell(row=last, column=9).value == pytest.approx(80.0)

    def test_analyst_and_developer_columns(self, db_session, minimal_scenario):
        """Аналитик и разработчик строки попадают в свои колонки; итоговая
        строка не пытается суммировать текстовые колонки."""
        item = db_session.query(BacklogItem).filter_by(title="Build feature").one()
        alice = db_session.query(Employee).filter_by(display_name="Alice").one()
        dave = db_session.query(Employee).filter_by(display_name="Dave").one()
        item.assignee_employee_id = alice.id
        item.assignee_manual = True
        item.developer_employee_id = dave.id
        db_session.flush()

        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]

        assert ws.cell(row=3, column=12).value == "Alice"
        assert ws.cell(row=3, column=13).value == "Dave"

        last = _row_of(ws, "Σ ИТОГО")
        assert ws.cell(row=last, column=9).value == pytest.approx(80.0)
        assert not ws.cell(row=last, column=12).value
        assert not ws.cell(row=last, column=13).value

    def test_each_table_has_own_filter(self, db_session, minimal_scenario):
        """Обычный фильтр на листе один, поэтому у каждой таблицы свои кнопки отбора;
        итоговая строка в отбор и сортировку не входит."""
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        assert dict(ws.tables.items()) == {
            "Included": "A2:M3", "Excluded": "A7:M8",
        }
        assert ws.auto_filter.ref is None

    def test_freeze_panes_a3(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        assert ws.freeze_panes == "A3"


class TestExcludedTable:
    """«Не вошло» — вторая таблица того же листа, под итогом первой."""

    def test_done_only_hidden_when_excluded(self, db_session, minimal_scenario):
        from app.models import Issue, Project

        project = Project(jira_project_id="px", key="ALPHA", name="Alpha")
        db_session.add(project)
        db_session.flush()
        for n, item in enumerate(db_session.query(BacklogItem).order_by(BacklogItem.title), 1):
            item.issue = Issue(
                jira_issue_id=str(n), key=f"ALPHA-{n}", summary=item.title,
                issue_type="Task", status="Готово", status_category="done",
                project_id=project.id,
            )
        db_session.flush()

        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        assert ws["A3"].value == "ALPHA-1"
        assert "ALPHA-2" not in [cell.value for cell in ws["A"]]
        assert _row_of(ws, "Не вошло (0 ")
        # Пустую таблицу «умной» не делаем: Excel не открывает таблицу без строк.
        assert list(ws.tables) == ["Included"]
        assert wb["Сводка"]["D6"].value == 0

    def test_title_strip(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        # Вошло: полоса, шапка, строка, итог; затем пустая строка и вторая таблица.
        assert ws.cell(row=5, column=1).value is None
        assert ws.cell(row=6, column=1).value == "Не вошло (1 задач)"

    def test_headers_same_as_included_table(self, db_session, minimal_scenario):
        """Колонки общие: таблицы стоят друг под другом."""
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        top = _row_of(ws, "Не вошло")
        header = [ws.cell(row=top + 1, column=c).value for c in range(1, 14)]
        assert header == ROW_HEADERS_EXPECTED

    def test_excluded_row_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        assert ws.cell(row=_row_of(ws, "Не вошло") + 2, column=2).value == "Skipped feature"

    def test_data_rows_have_grey_fill(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        cell = ws.cell(row=_row_of(ws, "Не вошло") + 2, column=2)
        assert cell.fill.fgColor.value.upper().endswith("FAFAFA")

    def test_developer_column_and_totals_row_survives(self, db_session, minimal_scenario):
        """Разработчик строки — в своей колонке; итоговая строка не падает
        на текстовых колонках «Аналитик»/«Разработчик»."""
        item = db_session.query(BacklogItem).filter_by(title="Skipped feature").one()
        dave = db_session.query(Employee).filter_by(display_name="Dave").one()
        item.developer_employee_id = dave.id
        db_session.flush()

        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]

        row = _row_of(ws, "Не вошло") + 2
        assert ws.cell(row=row, column=13).value == "Dave"
        last = ws.max_row
        assert "не вошло" in ws.cell(row=last, column=1).value
        assert ws.cell(row=last, column=9).value == pytest.approx(200.0)
        # Плана у невошедших нет — ни в строке, ни в итоге.
        assert not ws.cell(row=row, column=10).value
        assert not ws.cell(row=last, column=10).value
        assert not ws.cell(row=last, column=12).value
        assert not ws.cell(row=last, column=13).value


class TestReferenceSheet:
    def test_three_section_headers_present(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Справочник"]
        labels = [str(ws.cell(row=r, column=1).value or "") for r in range(1, ws.max_row + 1)]
        joined = " ".join(labels)
        assert "ПРАВИЛА" in joined
        assert "ВНЕШНИЙ QA" in joined
        assert "ОТСУТСТВИЯ" in joined

    def test_external_qa_when_set(self, db_session, minimal_scenario):
        scenario = db_session.get(PlanningScenario, minimal_scenario.scenario_id)
        scenario.external_qa_hours = 120.0
        db_session.flush()

        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Справочник"]
        qa_value_seen = False
        for r in range(1, ws.max_row + 1):
            v = ws.cell(row=r, column=2).value
            if v == 120 or v == 120.0 or (isinstance(v, str) and "120" in v):
                qa_value_seen = True
        assert qa_value_seen

    def test_external_qa_when_not_set(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Справочник"]
        all_text = " ".join(
            str(ws.cell(row=r, column=c).value or "")
            for r in range(1, ws.max_row + 1) for c in range(1, 9)
        )
        assert "не задан" in all_text

    def test_no_absences_message(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Справочник"]
        all_text = " ".join(
            str(ws.cell(row=r, column=c).value or "")
            for r in range(1, ws.max_row + 1) for c in range(1, 9)
        )
        assert "Отсутствий в квартале нет" in all_text

    def test_absences_table_when_present(self, db_session, minimal_scenario):
        from datetime import date as _d
        from app.models import Absence, AbsenceReason
        reason = AbsenceReason(
            code="vac", label="Отпуск", is_planned=True, color="#16A34A",
            sort_order=0,
        )
        db_session.add(reason)
        db_session.flush()
        emp = db_session.query(Employee).filter(Employee.display_name == "Dave").first()
        db_session.add(Absence(
            employee_id=emp.id,
            start_date=_d(2026, 4, 6),
            end_date=_d(2026, 4, 12),
            reason_id=reason.id,
            hours_total=40.0,
        ))
        db_session.flush()

        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Справочник"]

        found = False
        for r in range(1, ws.max_row + 1):
            if ws.cell(row=r, column=1).value == "Dave":
                found = True
                assert ws.cell(row=r, column=3).value == "Отпуск"
        assert found


class TestStructure:
    def test_workbook_has_three_sheets_in_order(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        assert wb.sheetnames == EXPECTED_SHEETS

    def test_unknown_scenario_raises(self, db_session):
        with pytest.raises(ValueError, match="not found"):
            ScenarioXlsxExporter(db_session, "no-such-id").build()


@pytest.fixture
def empty_scenario(db_session):
    """Сценарий-пустышка."""
    scenario = PlanningScenario(
        name="Empty", year=2026, quarter="Q3", team="Ghost", status="draft",
    )
    db_session.add(scenario)
    db_session.flush()

    class _R:
        pass
    r = _R()
    r.scenario_id = scenario.id
    return r


class TestPlannedHoursAssigneeByJiraName:
    """Если задача не привязана к сотруднику через assignee_employee_id,
    но в Jira-issue указан исполнитель по имени — роль резолвится через
    лookup по display_name (как в /planning endpoint)."""

    def test_jira_assignee_name_routes_analyst_hours_to_pm(self, db_session):
        from app.models import Issue, Project
        db_session.add_all([
            Role(code="analyst", label="Аналитик", color="#722ED1",
                 is_active=True, counts_in_planning=True),
            Role(code="project_manager", label="Руководитель проектов",
                 color="#FA8C16", is_active=True, counts_in_planning=True),
        ])
        db_session.flush()

        analyst_emp = Employee(
            jira_account_id="anl2", display_name="Анна А.", role="analyst",
            is_active=True,
        )
        pm_emp = Employee(
            jira_account_id="pm2", display_name="Пётр П.", role="project_manager",
            is_active=True,
        )
        db_session.add_all([analyst_emp, pm_emp])
        db_session.flush()
        db_session.add_all([
            EmployeeTeam(employee_id=analyst_emp.id, team="Gamma", is_primary=True),
            EmployeeTeam(employee_id=pm_emp.id, team="Gamma", is_primary=True),
        ])

        # Issue с assignee_display_name = "Пётр П." (по имени, без linked employee)
        proj = Project(jira_project_id="px", key="GAMMA", name="Gamma project")
        db_session.add(proj)
        db_session.flush()
        issue = Issue(
            jira_issue_id="i100", key="GAMMA-1",
            summary="Issue with PM name", issue_type="Task", status="Open",
            project_id=proj.id,
            assignee_display_name="Пётр П.",
        )
        db_session.add(issue)
        db_session.flush()

        # Backlog item — ассоциация только через issue, без assignee_employee_id
        item = BacklogItem(
            title="PM-driven via Jira",
            priority=1,
            estimate_hours=100,
            estimate_analyst_hours=100,
            issue_id=issue.id,
            # assignee_employee_id NOT set
        )
        db_session.add(item)
        db_session.flush()

        scenario = PlanningScenario(
            name="Gamma plan", year=2026, quarter="Q2",
            team="Gamma", status="draft",
        )
        db_session.add(scenario)
        db_session.flush()
        db_session.add(ScenarioAllocation(
            scenario_id=scenario.id, backlog_item_id=item.id,
            included_flag=True, planned_hours=100.0,
        ))
        db_session.flush()

        data = ScenarioXlsxExporter(db_session, scenario.id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]

        analyst_plan = None
        pm_plan = None
        for r in range(1, ws.max_row + 1):
            label = ws.cell(row=r, column=1).value
            if label == "Аналитик":
                analyst_plan = ws.cell(row=r, column=6).value
            elif label == "Руководитель проектов":
                pm_plan = ws.cell(row=r, column=6).value
        assert analyst_plan in (0, 0.0, None)
        assert pm_plan == pytest.approx(100.0)


class TestPlannedHoursManualAssignee:
    """Исполнителя сняли в сценарии вручную — имя исполнителя из Jira роль
    не подставляет, как и на экране сценария."""

    def test_manual_clear_ignores_jira_assignee_name(self, db_session):
        from app.models import Issue, Project
        db_session.add_all([
            Role(code="analyst", label="Аналитик", color="#722ED1",
                 is_active=True, counts_in_planning=True),
            Role(code="project_manager", label="Руководитель проектов",
                 color="#FA8C16", is_active=True, counts_in_planning=True),
        ])
        analyst_emp = Employee(
            jira_account_id="anl3", display_name="Анна А.", role="analyst",
            is_active=True,
        )
        pm_emp = Employee(
            jira_account_id="pm3", display_name="Пётр П.", role="project_manager",
            is_active=True,
        )
        proj = Project(jira_project_id="pd", key="DELTA", name="Delta project")
        db_session.add_all([analyst_emp, pm_emp, proj])
        db_session.flush()
        db_session.add_all([
            EmployeeTeam(employee_id=analyst_emp.id, team="Delta", is_primary=True),
            EmployeeTeam(employee_id=pm_emp.id, team="Delta", is_primary=True),
        ])
        issue = Issue(
            jira_issue_id="i300", key="DELTA-1", summary="PM in Jira",
            issue_type="Task", status="Open", project_id=proj.id,
            assignee_account_id="pm3", assignee_display_name="Пётр П.",
        )
        db_session.add(issue)
        db_session.flush()
        item = BacklogItem(
            title="Исполнителя сняли", priority=1,
            estimate_hours=100, estimate_analyst_hours=100,
            issue_id=issue.id,
            assignee_employee_id=None,
            assignee_manual=True,
            assignee_jira_account_at_choice="pm3",
        )
        scenario = PlanningScenario(
            name="Delta plan", year=2026, quarter="Q2", team="Delta", status="draft",
        )
        db_session.add_all([item, scenario])
        db_session.flush()
        db_session.add(ScenarioAllocation(
            scenario_id=scenario.id, backlog_item_id=item.id,
            included_flag=True, planned_hours=100.0,
        ))
        db_session.flush()

        ws = load_workbook(BytesIO(ScenarioXlsxExporter(db_session, scenario.id).build()))[
            "Сводка"
        ]

        plan = {
            ws.cell(row=r, column=1).value: ws.cell(row=r, column=6).value
            for r in range(1, ws.max_row + 1)
        }
        assert plan["Аналитик"] == pytest.approx(100.0)
        assert plan["Руководитель проектов"] in (0, 0.0, None)


class TestPlannedHoursAssigneeSubstitution:
    """Аналитический объём задачи, назначенной на РП/Консультанта,
    должен попасть в его роль, а не в «Аналитик»."""

    def test_pm_assignee_routes_analyst_hours_to_pm(self, db_session):
        # Setup: команда, аналитик, РП. Одна задача с назначенным РП.
        db_session.add_all([
            Role(code="analyst", label="Аналитик", color="#722ED1",
                 is_active=True, counts_in_planning=True),
            Role(code="project_manager", label="Руководитель проектов",
                 color="#FA8C16", is_active=True, counts_in_planning=True),
        ])
        db_session.flush()

        analyst_emp = Employee(
            jira_account_id="anl", display_name="Анна А.", role="analyst",
            is_active=True,
        )
        pm_emp = Employee(
            jira_account_id="pm1", display_name="Пётр П.", role="project_manager",
            is_active=True,
        )
        db_session.add_all([analyst_emp, pm_emp])
        db_session.flush()
        db_session.add_all([
            EmployeeTeam(employee_id=analyst_emp.id, team="Beta", is_primary=True),
            EmployeeTeam(employee_id=pm_emp.id, team="Beta", is_primary=True),
        ])

        item = BacklogItem(
            title="PM-driven feature",
            priority=1,
            estimate_hours=100,
            estimate_analyst_hours=100,
            assignee_employee_id=pm_emp.id,
        )
        db_session.add(item)
        db_session.flush()

        scenario = PlanningScenario(
            name="Beta plan", year=2026, quarter="Q2",
            team="Beta", status="draft",
        )
        db_session.add(scenario)
        db_session.flush()
        db_session.add(ScenarioAllocation(
            scenario_id=scenario.id, backlog_item_id=item.id,
            included_flag=True, planned_hours=100.0,
        ))
        db_session.flush()

        data = ScenarioXlsxExporter(db_session, scenario.id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb["Сводка"]

        # На «По ролям × месяцам»: ищем строку РП и Аналитик, проверяем «План»
        analyst_plan = None
        pm_plan = None
        for r in range(1, ws.max_row + 1):
            label = ws.cell(row=r, column=1).value
            if label == "Аналитик":
                analyst_plan = ws.cell(row=r, column=6).value
            elif label == "Руководитель проектов":
                pm_plan = ws.cell(row=r, column=6).value
        # Аналитик должен быть 0 (исполнитель — РП), РП — 100
        assert analyst_plan in (0, 0.0, None)
        assert pm_plan == pytest.approx(100.0)


class TestWrapAndBorders:
    """wrap_text=True и тонкая нижняя граница на data-строках."""

    def test_data_cell_has_wrap_text(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        # Cell with the title "Build feature"
        cell = ws.cell(row=3, column=2)
        assert cell.alignment.wrap_text is True

    def test_data_row_has_bottom_border(self, db_session, minimal_scenario):
        data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        ws = wb[ROWS]
        cell = ws.cell(row=3, column=2)
        assert cell.border.bottom is not None
        assert cell.border.bottom.style == "thin"


class TestEmpty:
    def test_build_does_not_crash(self, db_session, empty_scenario):
        data = ScenarioXlsxExporter(db_session, empty_scenario.scenario_id).build()
        assert data[:2] == b"PK"
        wb = load_workbook(BytesIO(data))
        assert wb.sheetnames == EXPECTED_SHEETS

    def test_empty_sections_render_safely(self, db_session, empty_scenario):
        data = ScenarioXlsxExporter(db_session, empty_scenario.scenario_id).build()
        wb = load_workbook(BytesIO(data))
        # Сводка — title strip + section headers should still be there
        ws = wb["Сводка"]
        assert ws.cell(row=4, column=1).value == "СВОДКА"
        # Справочник — "Отсутствий в квартале нет" message
        ws_ref = wb["Справочник"]
        all_text = " ".join(
            str(ws_ref.cell(row=r, column=c).value or "")
            for r in range(1, ws_ref.max_row + 1) for c in range(1, 9)
        )
        assert "Отсутствий в квартале нет" in all_text


def test_jira_key_links_to_base_url(db_session, minimal_scenario):
    """Ключ задачи — ссылка на Jira: адрес ищется по названию настройки."""
    from app.models import AppSetting, Issue, Project

    proj = Project(jira_project_id="pl", key="LINK", name="Link project")
    db_session.add_all([proj, AppSetting(key="jira_base_url", value="https://jira.example")])
    db_session.flush()
    issue = Issue(
        jira_issue_id="il1", key="LINK-1", summary="s",
        issue_type="Task", status="Open", project_id=proj.id,
    )
    db_session.add(issue)
    db_session.flush()
    item = db_session.query(BacklogItem).filter_by(title="Build feature").one()
    item.issue_id = issue.id
    db_session.flush()

    data = ScenarioXlsxExporter(db_session, minimal_scenario.scenario_id).build()
    cell = load_workbook(BytesIO(data))[ROWS].cell(row=3, column=1)
    assert cell.value == "LINK-1"
    assert cell.hyperlink.target == "https://jira.example/browse/LINK-1"
