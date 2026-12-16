"""Сервис экспортов отчётов в xlsx / pdf.

Генерит байты готовых файлов. Эндпоинты оборачивают результат в
StreamingResponse с нужным MIME-типом.

Формат экспортов:
- **Аналитика (xlsx)** — многолистовая книга с агрегатами из
  AnalyticsService (сотрудники/проекты/категории/периоды/переключения).
- **Аналитика (pdf)** — сводный отчёт с теми же таблицами, простой layout.
- **Сценарий (xlsx)** — один лист со сводкой сценария и таблицей
  раскладок.

Все модули импортируются лениво внутри методов, чтобы отсутствие одной
из библиотек не ломало импорт остального проекта.
"""

from datetime import datetime
from io import BytesIO
from typing import Optional

from sqlalchemy.orm import Session


class ExportService:
    """Сервис экспортов аналитики и сценариев планирования."""

    def __init__(self, db: Session):
        self.db = db

    # === Helpers ===

    @staticmethod
    def _fmt_period(start: Optional[datetime], end: Optional[datetime]) -> str:
        if not start and not end:
            return "за всё время"
        s = start.strftime("%Y-%m-%d") if start else "…"
        e = end.strftime("%Y-%m-%d") if end else "…"
        return f"{s} — {e}"

    # === Capacity: Excel ===

    def export_capacity_xlsx(self, year: int, quarter: int) -> bytes:
        """Excel-выгрузка квартальной ёмкости команды с группировкой по команде."""
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment

        from app.services.capacity_service import CapacityService

        MONTH_LABELS = {
            1: "Янв", 2: "Фев", 3: "Мар", 4: "Апр", 5: "Май", 6: "Июн",
            7: "Июл", 8: "Авг", 9: "Сен", 10: "Окт", 11: "Ноя", 12: "Дек",
        }
        Q = {1: (1, 2, 3), 2: (4, 5, 6), 3: (7, 8, 9), 4: (10, 11, 12)}

        rows = CapacityService(self.db).team_quarter_capacity(year, quarter)

        wb = Workbook()
        ws = wb.active
        ws.title = f"Capacity Q{quarter} {year}"

        bold = Font(bold=True)
        team_fill = PatternFill("solid", fgColor="FFF2E8")
        right = Alignment(horizontal="right")

        months = Q[quarter]
        header: list = ["Сотрудник"]
        for m in months:
            header += [f"{MONTH_LABELS[m]} План", f"{MONTH_LABELS[m]} Факт", f"{MONTH_LABELS[m]} %"]
        header += ["Итого План", "Итого Факт", "Итого %"]
        ws.append(header)
        for c in ws[1]:
            c.font = bold

        groups: dict[str, list] = {}
        for r in rows:
            key = r.team or "__none__"
            groups.setdefault(key, []).append(r)
        ordered_keys = sorted([k for k in groups if k != "__none__"])
        if "__none__" in groups:
            ordered_keys.append("__none__")

        def _pct(plan: float, fact: float) -> str:
            return f"{round(fact / plan * 100)}%" if plan > 0 else "—"

        def _month_value(r, m, attr):
            mc = next((x for x in r.months if x.month == m), None)
            return getattr(mc, attr) if mc else 0.0

        for k in ordered_keys:
            members = groups[k]
            label = "Без команды" if k == "__none__" else k

            team_plan_per_m = [sum(_month_value(r, m, "available_hours") for r in members) for m in months]
            team_fact_per_m = [sum(_month_value(r, m, "fact_hours") for r in members) for m in months]

            team_row: list = [label]
            for plan, fact in zip(team_plan_per_m, team_fact_per_m):
                team_row += [round(plan, 1), round(fact, 1), _pct(plan, fact)]
            total_plan = sum(r.total_available_hours for r in members)
            total_fact = sum(r.total_fact_hours for r in members)
            team_row += [round(total_plan, 1), round(total_fact, 1), _pct(total_plan, total_fact)]
            ws.append(team_row)
            for c in ws[ws.max_row]:
                c.font = bold
                c.fill = team_fill

            for r in members:
                emp_row: list = [r.employee_name]
                for m in months:
                    mc = next((x for x in r.months if x.month == m), None)
                    if mc is None:
                        emp_row += ["", "", ""]
                    else:
                        emp_row += [round(mc.available_hours, 1), round(mc.fact_hours, 1), _pct(mc.available_hours, mc.fact_hours)]
                emp_row += [round(r.total_available_hours, 1), round(r.total_fact_hours, 1), _pct(r.total_available_hours, r.total_fact_hours)]
                ws.append(emp_row)
                for c in ws[ws.max_row][1:]:
                    c.alignment = right

        ws.column_dimensions["A"].width = 28
        for col_letter in "BCDEFGHIJKLM":
            ws.column_dimensions[col_letter].width = 12

        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()

    # === Analytics Report: Excel ===

    def export_analytics_report_xlsx(
        self,
        report: "AnalyticsReportResponse",
        visible_columns: list[str],
        hierarchy: bool = False,
    ) -> bytes:
        """Xlsx-выгрузка иерархического отчёта Аналитики (по задачам).

        В режиме «Иерархия» задачи идут деревом: ключ сдвигается отступом по
        уровню вложенности, строки собираются в складные группы Excel.
        """
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "Аналитика"

        # «Группа» — группа внутри команды у задачи. У команд без деления пусто.
        base_headers = [
            "Команда", "Группа", "Роль", "Сотрудник", "Вид работ", "Категория",
            "Ключ", "Заголовок", "Тип", "Статус", "Часы факт",
        ]
        if hierarchy:
            base_headers.insert(6, "Уровень")
        col_label_map = {
            "plan_hours": "Часы план",
            "pct_plan": "% план",
            "pct_total": "% от итога",
            "worklog_count": "Ворклогов",
            "issue_count": "Задач",
            "employee_count": "Сотрудников",
            "avg_worklog_minutes": "Ср.мин",
            "last_worklog_at": "Последний ворклог",
            "assignee_name": "Исполнитель",
        }
        opt_headers = []
        opt_keys = []
        for col in visible_columns:
            label = col_label_map.get(col)
            if label:
                opt_headers.append(label)
                opt_keys.append(col)

        ws.append(base_headers + opt_headers)

        def optional_cells(issue) -> list:
            cells: list = []
            for k in opt_keys:
                if k == "plan_hours":
                    cells.append(issue.totals.plan_hours if issue.totals.plan_hours is not None else "")
                elif k == "pct_plan":
                    cells.append(issue.totals.pct_plan if issue.totals.pct_plan is not None else "")
                elif k == "pct_total":
                    cells.append(issue.totals.pct_total)
                elif k == "worklog_count":
                    cells.append(issue.totals.worklog_count)
                elif k == "issue_count":
                    cells.append(issue.totals.issue_count)
                elif k == "employee_count":
                    cells.append(issue.totals.employee_count)
                elif k == "avg_worklog_minutes":
                    cells.append(issue.totals.avg_worklog_minutes)
                elif k == "last_worklog_at":
                    cells.append(issue.last_worklog_at.isoformat() if issue.last_worklog_at else "")
                elif k == "assignee_name":
                    cells.append(issue.assignee_name or "")
                else:
                    cells.append("")
            return cells

        def write_issue(issue, group_cells: list, depth: int) -> None:
            key_cell = ("    " * depth + issue.key) if hierarchy else issue.key
            row: list = list(group_cells)
            row.insert(1, issue.subgroup_name or "")
            if hierarchy:
                row.append(depth + 1)
            row += [
                key_cell,
                issue.summary,
                issue.issue_type,
                issue.status,
                issue.totals.fact_hours,
            ]
            ws.append(row + optional_cells(issue))
            if hierarchy and depth:
                # Excel сворачивает уровни начиная с 1 — верхние задачи остаются видимыми.
                ws.row_dimensions[ws.max_row].outlineLevel = min(depth, 7)
            for child in issue.children:
                write_issue(child, group_cells, depth + 1)

        for team in report.teams:
            for role in team.roles:
                for emp in role.employees:
                    for wt in emp.work_types:
                        for cat in wt.categories:
                            group_cells = [
                                team.team or "Без команды",
                                role.role_label,
                                emp.name,
                                wt.label,
                                cat.label,
                            ]
                            for issue in cat.issues:
                                write_issue(issue, group_cells, 0)

        if hierarchy:
            ws.sheet_properties.outlinePr.summaryBelow = False

        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()

    # === Scenario: Excel ===

    def build_scenario_xlsx(self, scenario_id: str) -> bytes:
        """Собрать xlsx со сводкой и раскладкой сценария — делегирует в ScenarioXlsxExporter."""
        from app.services.scenario_xlsx_export import ScenarioXlsxExporter

        return ScenarioXlsxExporter(self.db, scenario_id).build()
