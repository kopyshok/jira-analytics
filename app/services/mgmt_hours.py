"""Часы управления, распределённые на эпики, — одно правило на весь сервис.

В конце месяца управленческое время переносят списаниями прямо на эпики и
инициативы. Это не работа по проекту: в проектный факт такие часы не идут,
показываются отдельно. У сотрудника в списанном за период они остаются.

Списание считается часами управления, если лежит на самом эпике или
инициативе и подходит под оба заполненных условия настроек: не раньше даты
и с фразой в комментарии. Пустое условие не ограничивает; оба пустые —
правило выключено.

Все расчёты подставляют условие отсюда (``is_mgmt`` / ``not_mgmt``), своё
не пишут: иначе экраны разойдутся при смене настроек.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from io import BytesIO
from typing import Any, Optional

from sqlalchemy import and_, exists, func, not_, or_
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import ColumnElement

from app.models import AppSetting, Employee, Issue, Worklog

KEY_FROM = "mgmt_hours_from"
KEY_PHRASE = "mgmt_hours_comment"
SETTING_KEYS = (KEY_FROM, KEY_PHRASE)
# Категория таких списаний в отчётах по людям (справочник «Категории работ»).
CATEGORY = "mgmt_redistributed"
# Задача-держатель списания в подзапросе. Один на модуль: собирать новый
# псевдоним на каждый вызов — несколько миллисекунд, а вызовов десятки.
_HOLDER = aliased(Issue)


@dataclass(frozen=True)
class Rule:
    start: Optional[date]
    phrase: str

    @property
    def enabled(self) -> bool:
        return bool(self.start or self.phrase)


def parse_start(raw: Optional[str]) -> Optional[date]:
    """Дата начала из настройки; пусто — без ограничения. Мусор — ValueError."""
    raw = (raw or "").strip()
    return date.fromisoformat(raw) if raw else None


def read_rule(db: Session) -> Rule:
    values = dict(
        db.query(AppSetting.key, AppSetting.value).filter(AppSetting.key.in_(SETTING_KEYS)).all()
    )
    try:
        start = parse_start(values.get(KEY_FROM))
    except ValueError:
        start = None
    return Rule(start=start, phrase=(values.get(KEY_PHRASE) or "").strip())


def is_mgmt(db: Session, wl: Any = Worklog) -> ColumnElement[bool]:
    """Условие «списание — распределённые часы управления» для запроса по ``wl``.

    Задачу подключать не нужно: тип проверяется подзапросом по ключу, и
    только у строк, прошедших дату и фразу, — на скорость остальных запросов
    условие не влияет.
    """
    rule = read_rule(db)
    if not rule.enabled:
        # «Никогда», но выражением по колонке: константу нельзя ставить в
        # GROUP BY — SQLite читает её как номер колонки, PostgreSQL отвергает.
        return wl.id.is_(None)
    from app.services.backlog_service import initiative_filter  # импорт по месту: цикл
    from app.services.stage_rules import EPICS

    terms: list[ColumnElement[bool]] = []
    if rule.start:
        terms.append(wl.started_at >= datetime.combine(rule.start, time.min))
    if rule.phrase:
        comment = func.coalesce(wl.comment_text, "")
        if db.get_bind().dialect.name == "sqlite":
            # LIKE в SQLite не различает регистр латиницы, PostgreSQL различает.
            terms.append(func.instr(comment, rule.phrase) > 0)
        else:
            terms.append(comment.contains(rule.phrase, autoescape=True))
    terms.append(
        exists().where(
            _HOLDER.id == wl.issue_id,
            or_(_HOLDER.issue_type.in_(EPICS), initiative_filter(_HOLDER)),
        )
    )
    return and_(*terms)


def not_mgmt(db: Session, wl: Any = Worklog) -> ColumnElement[bool]:
    """Условие для проектного факта: всё, кроме распределённых часов управления."""
    return not_(is_mgmt(db, wl))


REPORT_COLUMNS = ("Проект", "Эпик", "Команда эпика", "Сотрудник", "Часы")


def report(
    db: Session,
    start: date,
    end: date,
    teams: Optional[list[str]] = None,
    subgroups: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """Отчёт «Часы управления»: сколько и кто распределил на каждый эпик за период.

    Отборы те же, что у отчёта Аналитики: команда — по участию сотрудника
    на дату списания, группа — по задаче. Поэтому итог сходится с категорией
    «Управление (распределено)» в том же срезе.
    """
    from app.services import subgroup_filter as sgf  # импорт по месту: цикл
    from app.services import team_membership as tm
    from app.services.stage_rules import EPICS

    project = aliased(Issue)
    q = (
        db.query(
            Issue.key, Issue.summary, Issue.team, Issue.issue_type,
            project.key, project.summary,
            Employee.display_name,
            func.sum(Worklog.time_spent_seconds),
        )
        .join(Issue, Issue.id == Worklog.issue_id)
        .outerjoin(project, project.id == Issue.parent_id)
        .join(Employee, Employee.id == Worklog.employee_id)
        .filter(
            is_mgmt(db),
            Worklog.started_at >= datetime.combine(start, time.min),
            Worklog.started_at < datetime.combine(end + timedelta(days=1), time.min),
        )
    )
    if teams:
        q = q.filter(tm.membership_on_column_exists(teams, Worklog.employee_id, Worklog.started_at))
    sg_clause = sgf.issue_clause(subgroups, sgf.unrestricted_teams(db, teams, subgroups))
    if sg_clause is not None:
        q = q.filter(sg_clause)
    rows = q.group_by(
        Issue.id, Issue.key, Issue.summary, Issue.team, Issue.issue_type,
        project.id, project.key, project.summary,
        Employee.id, Employee.display_name,
    ).all()
    out = []
    for key, summary, team, kind, p_key, p_summary, employee, secs in rows:
        # Эпик — этап проекта-родителя (его может и не быть); списание на самой
        # инициативе относится к проекту целиком, эпика у него нет.
        is_epic = kind in EPICS
        out.append({
            "project_key": p_key if is_epic else key,
            "project_summary": p_summary if is_epic else summary,
            "epic_key": key if is_epic else None,
            "epic_summary": summary if is_epic else None,
            "team": team,
            "employee": employee,
            "hours": round((secs or 0) / 3600.0, 2),
        })
    out.sort(key=lambda r: (r["project_key"] or "", r["epic_key"] or "", -r["hours"], r["employee"]))
    return out


def report_xlsx(rows: list[dict[str, Any]], start: date, end: date) -> bytes:
    """Тот же отчёт файлом: плоская таблица и строка итога."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Часы управления"
    ws.append([f"Часы управления на эпиках: {start:%d.%m.%Y} – {end:%d.%m.%Y}"])
    ws.append(list(REPORT_COLUMNS))
    for r in rows:
        ws.append([
            f"{r['project_key'] or ''} {r['project_summary'] or ''}".strip() or "—",
            f"{r['epic_key'] or ''} {r['epic_summary'] or ''}".strip() or "—",
            r["team"] or "",
            r["employee"],
            r["hours"],
        ])
    ws.append(["Итого", "", "", "", round(sum(r["hours"] for r in rows), 2)])
    bold = Font(bold=True)
    for row in (1, 2, ws.max_row):
        for cell in ws[row]:
            cell.font = bold
    for col, width in zip("ABCDE", (60, 60, 32, 28, 10)):
        ws.column_dimensions[col].width = width
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
