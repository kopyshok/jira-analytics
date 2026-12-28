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
from datetime import date, datetime, time
from typing import Any, Optional

from sqlalchemy import and_, exists, false, func, not_, or_
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import ColumnElement

from app.models import AppSetting, Issue, Worklog

KEY_FROM = "mgmt_hours_from"
KEY_PHRASE = "mgmt_hours_comment"
SETTING_KEYS = (KEY_FROM, KEY_PHRASE)
# Категория таких списаний в отчётах по людям (справочник «Категории работ»).
CATEGORY = "mgmt_redistributed"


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
        return false()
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
    holder = aliased(Issue)
    terms.append(
        exists().where(
            holder.id == wl.issue_id,
            or_(holder.issue_type.in_(EPICS), initiative_filter(holder)),
        )
    )
    return and_(*terms)


def not_mgmt(db: Session, wl: Any = Worklog) -> ColumnElement[bool]:
    """Условие для проектного факта: всё, кроме распределённых часов управления."""
    return not_(is_mgmt(db, wl))
