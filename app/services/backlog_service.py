"""Бэклог проектов и самостоятельных задач категории «Проекты».

Бэклог — пул всех задач-инициатив без привязки к кварталу. Квартальный
план собирается в сценариях отметками по элементам бэклога.

Jira — источник истины для задач-инициатив; локально не трогаются только
поля, которые PM заводит вручную: ``priority``, ``opo_analyst_ratio``,
``id``, ``created_at``.

Автосинк черновых сценариев: при создании/разархивации BacklogItem
в каждом draft-сценарии появляется ScenarioAllocation с дефолтами
(``included_flag=False``, ``planned_hours=0``); при архивации
BacklogItem allocations в draft-сценариях удаляются. Утверждённые
сценарии не трогаются. Категория задачи решает, попадает ли она в
сценарий — наличие parent (Эпик/контейнер) не блокирует.
"""

import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, Optional, cast

from sqlalchemy import func, or_
from sqlalchemy.orm import Query, Session, aliased

from app.models import AppSetting, BacklogItem, Employee, Issue, PlanningScenario, Project, ScenarioAllocation
from app.services.hierarchy_rules import is_planning_leaf, is_service_epic, load_rules


BACKLOG_CATEGORY = "initiatives_rfa"
TRACKED_CATEGORIES = {BACKLOG_CATEGORY}

# Статусы Jira, эквивалентные отмене/отклонению. Совпадает с фильтром
# Архив-вкладки бэклога (app/api/endpoints/backlog.py) — единый источник
# истины: задача в одном из этих статусов автоматически архивируется.
CANCEL_STATUSES = frozenset({
    "Отменено", "Отменена", "Отменён", "Отклонено", "Отклонена",
    "Cancelled", "Canceled", "Rejected", "Won't Do", "Won't Fix",
})


def is_cancel_like(issue: "Issue") -> bool:
    """True если статус задачи означает отмену/отклонение."""
    return bool(issue.status) and issue.status in CANCEL_STATUSES

# Стандартное поле Jira «Priority» → числовой приоритет бэклога.
# Перетирает ручной приоритет: PM выбрал «Jira — источник истины».
JIRA_PRIORITY_MAP: dict[str, int] = {
    "highest": 1,
    "high": 2,
    "medium": 3,
    "low": 4,
    "lowest": 5,
    # Часто встречающиеся локализованные/расширенные значения.
    "срочный": 1,
    "urgent": 1,
    "blocker": 1,
    "высокий": 2,
    "средний": 3,
    "normal": 3,
    "низкий": 4,
}


def _jira_priority_to_int(raw: Optional[str]) -> Optional[int]:
    """Маппинг строкового приоритета Jira в число 1..5. Неизвестное → None."""
    if not raw:
        return None
    return JIRA_PRIORITY_MAP.get(raw.strip().lower())


def approved_included_backlog_ids(db: Session) -> set[str]:
    """BacklogItem.id, уже включённые (included_flag=True) в утверждённый сценарий.

    Используется чтобы не предлагать эти инициативы в новых/черновых сценариях:
    они уже зафиксированы в утверждённом квартальном плане.
    """
    return {
        bid
        for (bid,) in db.query(ScenarioAllocation.backlog_item_id)
        .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
        .filter(
            PlanningScenario.status == "approved",
            ScenarioAllocation.included_flag == True,  # noqa: E712
        )
        .distinct()
        .all()
    }


def is_initiative_type(issue_type: Optional[str]) -> bool:
    return (issue_type or "").lower().startswith(("инициатива", "initiative"))


def initiative_filter(model=Issue):
    """Инициативы обоих вариантов названия типа в Jira."""
    return or_(model.issue_type.like("Инициатива%"), model.issue_type.like("Initiative%"))


def project_rows(db: Session, *, item_id: str | None = None) -> tuple[set[str], set[str], set[str]]:
    """BacklogItem.id по единой схеме «проект — этапы».

    Возвращает проекты (инициативы), этапы (эпики под инициативой) и эпики
    «Проектов» без родительской инициативы. В сценарии
    отмечается проект целиком, этапы видны в «Целевых задачах». Эпик проекта
    без инициативы не планируется: укажите инициативу или смените категорию.
    """
    parent = aliased(Issue)
    rows = (
        db.query(BacklogItem.id, Issue.issue_type, Issue.category, parent.issue_type)
        .join(Issue, BacklogItem.issue_id == Issue.id)
        .outerjoin(parent, parent.id == Issue.parent_id)
        .filter(or_(Issue.issue_type.in_(("Эпик", "Epic")),
                    Issue.issue_type.like("Инициатива%"), Issue.issue_type.like("Initiative%")))
    )
    if item_id is not None:
        rows = rows.filter(BacklogItem.id == item_id)
    projects, stages, orphans = set(), set(), set()
    for bid, issue_type, category, parent_type in rows:
        if is_initiative_type(issue_type):
            projects.add(bid)
        elif is_initiative_type(parent_type):
            stages.add(bid)
        elif category == BACKLOG_CATEGORY:
            orphans.add(bid)
    return projects, stages, orphans


def approved_conflict_ids(db: Session, year, quarter, projects: Optional[set] = None, team=None,
                          *, item_id: str | None = None) -> set[str]:
    """Утверждённые работы, которые не предлагаем в черновик квартала.

    Проект идёт несколько кварталов и у нескольких команд: он исключается, только
    если утверждён этой же командой в этом же квартале. Остальное — по любому утверждению.
    """
    if projects is None:
        projects = project_rows(db)[0]
    rows = (
        db.query(ScenarioAllocation.backlog_item_id, PlanningScenario.year, PlanningScenario.quarter,
                 PlanningScenario.team)
        .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
        .filter(PlanningScenario.status == "approved", ScenarioAllocation.included_flag == True)  # noqa: E712
    )
    if item_id is not None:
        rows = rows.filter(ScenarioAllocation.backlog_item_id == item_id)
    from app.services.plan_common import _quarter_variants
    quarters = _quarter_variants(quarter) if quarter is not None else [None]
    blocked = {bid for bid, y, q, t in rows if bid not in projects or (y == year and q in quarters and t == team)}
    # В старой утверждённой версии могли остаться этапы. Не предлагать поверх них
    # второй раз их проект в том же квартале той же команды.
    parent = aliased(BacklogItem)
    stages = db.query(parent.id).select_from(ScenarioAllocation).join(
        PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id
    ).join(BacklogItem, BacklogItem.id == ScenarioAllocation.backlog_item_id).join(
        Issue, Issue.id == BacklogItem.issue_id
    ).join(parent, parent.issue_id == Issue.parent_id).filter(
        PlanningScenario.status == "approved", PlanningScenario.team == team,
        PlanningScenario.year == year, PlanningScenario.quarter.in_(quarters),
        ScenarioAllocation.included_flag.is_(True), Issue.issue_type.in_(("Эпик", "Epic")),
        Issue.team == team,
    )
    if item_id is not None:
        stages = stages.filter(parent.id == item_id)
    return blocked | {pid for pid, in stages if pid in projects}


def descendant_backlog_ids_of_included_ancestors(db: Session) -> set[str]:
    """BacklogItem.id, чьи задачи имеют предка (любой глубины), уже включённого
    в утверждённый сценарий.

    Используется чтобы не показывать детей утверждённой инициативы как
    отдельных кандидатов в новых/черновых сценариях. Сам предок (тот, что
    помечен included) исключён: он-то и есть утверждённая инициатива.
    """
    included_issue_ids = {
        iid
        for (iid,) in db.query(Issue.id)
        .join(BacklogItem, BacklogItem.issue_id == Issue.id)
        .join(ScenarioAllocation, ScenarioAllocation.backlog_item_id == BacklogItem.id)
        .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
        .filter(
            PlanningScenario.status == "approved",
            ScenarioAllocation.included_flag == True,  # noqa: E712
        )
        .distinct()
        .all()
    }
    if not included_issue_ids:
        return set()
    # Спускаемся вниз слоями от утверждённых предков по индексу parent_id.
    # Раньше строили карту «ребёнок → родитель» по ВСЕМ задачам (сотни тысяч
    # строк) и шли вверх от каждого элемента бэклога — ~300 мс на каждый вызов,
    # а вызывается он на каждом чтении раскладок сценария.
    descendant_issue_ids: set[str] = set()
    frontier: set[str] = set(included_issue_ids)
    while frontier:
        next_layer: set[str] = set()
        batch_ids = list(frontier)
        for start in range(0, len(batch_ids), 500):
            rows = (
                db.query(Issue.id)
                .filter(Issue.parent_id.in_(batch_ids[start : start + 500]))
                .all()
            )
            for (child_id,) in rows:
                if child_id in included_issue_ids or child_id in descendant_issue_ids:
                    continue
                next_layer.add(child_id)
        descendant_issue_ids |= next_layer
        frontier = next_layer
    if not descendant_issue_ids:
        return set()
    descendants: set[str] = set()
    ids = list(descendant_issue_ids)
    for start in range(0, len(ids), 500):
        rows = (
            db.query(BacklogItem.id)
            .filter(BacklogItem.issue_id.in_(ids[start : start + 500]))
            .all()
        )
        descendants |= {bid for (bid,) in rows}
    return descendants


MULTI_TEAM_LOCK_KEY = "planning_multi_team_by_epics"


def parse_participating_teams(raw: Optional[str]) -> list[str]:
    """Список участвующих команд из JSON-поля Jira. Мусор — пустой список."""
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [str(t) for t in value if t]


def issue_is_multi_team(issue: Optional[Issue]) -> bool:
    """Задачу делают несколько команд — или не та команда, что владеет продуктом.

    Признак: участвующих команд больше одной, либо участвующая одна, но
    отличается от продуктовой. Поле не заполнено — признака нет.
    """
    if issue is None:
        return False
    return teams_make_multi_team(issue.team, issue.participating_teams)


def teams_make_multi_team(team: Optional[str], participating_raw: Optional[str]) -> bool:
    """Тот же признак, что ``issue_is_multi_team``, — по полям задачи, без её загрузки."""
    teams = parse_participating_teams(participating_raw)
    if not teams:
        return False
    if len(teams) > 1:
        return True
    return bool(team) and teams[0] != team


def multi_team_lock_enabled(db: Session) -> bool:
    """Блокировка планирования мультикомандных RFA целиком. По умолчанию — включена."""
    row = db.query(AppSetting).filter(AppSetting.key == MULTI_TEAM_LOCK_KEY).first()
    if row is None or row.value is None:
        return True
    return str(row.value).strip().lower() not in ("false", "0", "off", "no")


def effective_planning_mode(
    item: BacklogItem, issue: Optional[Issue], lock_enabled: bool
) -> str:
    """Режим планирования группы с учётом блокировки мультикомандных RFA."""
    if lock_enabled and issue_is_multi_team(issue):
        return "by_epics"
    return item.planning_mode or "whole"


_IN_CHUNK = 500

# Дочерние строки в проверке «есть ребёнок» — один раз на модуль: новый
# псевдоним на каждый вызов заново собирает запрос и стоит миллисекунды
# на каждый одиночный ответ.
_ChildIssue = aliased(Issue)
_ChildItem = aliased(BacklogItem)


def _rows_in_chunks(query: Query, column: Any, ids: Iterable[str]) -> list[Any]:
    """Строки запроса с условием ``column IN ids`` — пачками по ``_IN_CHUNK``."""
    id_list = list(ids)
    rows: list[Any] = []
    for start in range(0, len(id_list), _IN_CHUNK):
        rows += query.filter(column.in_(id_list[start : start + _IN_CHUNK])).all()
    return rows


def group_parents(
    db: Session, issue_ids: Optional[Iterable[str]] = None
) -> list[tuple[BacklogItem, Issue]]:
    """Родители групп: элементы бэклога, у которых есть прямой ребёнок
    в активном бэклоге. Тот же признак, что ``has_children_in_backlog``.

    ``issue_ids`` — искать родителей только среди этих задач. Ребёнка ищем
    по-прежнему во всём бэклоге: для этих задач ответ тот же, что без отбора.
    """
    child_exists = (
        db.query(_ChildItem.id)
        .join(_ChildIssue, _ChildItem.issue_id == _ChildIssue.id)
        .filter(
            _ChildIssue.parent_id == Issue.id,
            _ChildItem.archived_at.is_(None),
        )
        .exists()
    )
    query = (
        db.query(BacklogItem, Issue)
        .join(Issue, BacklogItem.issue_id == Issue.id)
        .filter(BacklogItem.archived_at.is_(None), child_exists)
    )
    rows = query.all() if issue_ids is None else _rows_in_chunks(query, Issue.id, issue_ids)
    return cast(list[tuple[BacklogItem, Issue]], rows)


def service_epic_backlog_ids(db: Session) -> set[str]:
    """BacklogItem.id служебных эпиков (Дискавери внутри RFA) по действующим правилам."""
    rules = load_rules(db)
    if not any(r.require_parent and not r.is_container for r in rules):
        return set()
    rows = (
        db.query(BacklogItem.id, Project.key, Issue.issue_type)
        .join(Issue, BacklogItem.issue_id == Issue.id)
        .outerjoin(Project, Issue.project_id == Project.id)
        .filter(Issue.parent_id.isnot(None))
        .all()
    )
    return {
        bid
        for bid, project_key, issue_type in rows
        if is_service_epic(
            rules, project_key=project_key or "", issue_type=issue_type or "", has_parent=True
        )
    }


def not_in_plan_backlog_ids(db: Session) -> set[str]:
    """Элементы бэклога со снятой галочкой «В план» — не кандидаты ни в один сценарий.

    Проекта это не касается: галочка одна на все команды, а проект каждая команда
    планирует сама; у прежних проектов «по эпикам» она снята по смыслу старой схемы.
    """
    return {
        bid
        for (bid,) in db.query(BacklogItem.id)
        .filter(BacklogItem.included_in_planning.is_(False))
        .all()
    } - project_rows(db)[0]


def _mode_groups(
    db: Session, lock_enabled: bool, issue_ids: Optional[Iterable[str]] = None
) -> tuple[list[tuple[BacklogItem, Issue]], set[str]]:
    """Группы RFA по режиму планирования — по всему бэклогу, без фильтров списка.

    Возвращает родителей «по эпикам» (режим выбран или навязан
    мультикомандностью) и BacklogItem.id обычных детей родителей «целиком».
    Служебные эпики (Дискавери) в дети не входят: их часы идут сверх родителя.

    ``issue_ids`` — считать только для этих задач: и родителей, и детей ищем
    среди них. Есть ли у родителя ребёнок, решает весь бэклог, поэтому для
    задачи, чей родитель тоже в отборе, ответ тот же, что без отбора.
    """
    scope = None if issue_ids is None else set(issue_ids)
    by_epics: list[tuple[BacklogItem, Issue]] = []
    whole_parent_issue_ids: set[str] = set()
    for item, issue in group_parents(db, scope):
        if effective_planning_mode(item, issue, lock_enabled) == "by_epics":
            by_epics.append((item, issue))
        else:
            whole_parent_issue_ids.add(issue.id)
    if not whole_parent_issue_ids:
        return by_epics, set()
    children = (
        db.query(BacklogItem.id, Issue.parent_id, Project.key, Issue.issue_type)
        .join(Issue, BacklogItem.issue_id == Issue.id)
        .outerjoin(Project, Issue.project_id == Project.id)
        .filter(BacklogItem.archived_at.is_(None))
    )
    if scope is None:
        rows = _rows_in_chunks(children, Issue.parent_id, whole_parent_issue_ids)
    else:
        rows = _rows_in_chunks(children, Issue.id, scope)
    rules = load_rules(db)
    whole_children = {
        bid
        for bid, parent_id, project_key, issue_type in rows
        if parent_id in whole_parent_issue_ids
        and not is_service_epic(
            rules, project_key=project_key or "", issue_type=issue_type or "", has_parent=True
        )
    }
    return by_epics, whole_children


def mode_group_ids(
    db: Session, lock_enabled: bool, issue_ids: Optional[Iterable[str]] = None
) -> tuple[set[str], set[str]]:
    """BacklogItem.id родителей «по эпикам» и обычных детей родителей «целиком».

    Тот же расчёт, что у отбора кандидатов (``mode_excluded_backlog_ids``), —
    для строки списка: список с фильтром команды или на другой вкладке не
    видит всей группы. ``issue_ids`` — задачи строк и их родителей: ответ по
    строкам тот же, что по всему бэклогу, но весь бэклог не перебирается.
    """
    by_epics, whole_children = _mode_groups(db, lock_enabled, issue_ids)
    return {item.id for item, _ in by_epics}, whole_children


def mode_excluded_backlog_ids(db: Session, items: list[BacklogItem] | None = None) -> set[str]:
    """BacklogItem.id, исключённые из кандидатов режимом планирования группы.

    Две зеркальные ситуации:

    1. ``by_epics`` — RFA-родитель: в сценарий идут дочерние Эпики, а сам он
       контекст. Вернуть его в кандидаты можно галочкой «Включить саму RFA»
       (``included_in_planning=True``) — но не когда режим навязан
       мультикомандностью, там планировать RFA целиком запрещено.
    2. ``whole`` — прямые дети RFA-родителя: часы уже сидят в самой RFA,
       отдельным кандидатом ребёнок идти не должен, иначе двойной счёт.
       Служебные эпики (Дискавери) не исключаются: их часы идут сверх
       родителя, участие решает галочка «В план».

    Обе проверки работают только для родителей, у которых реально есть
    ребёнок в активном бэклоге — одиночная задача из планирования не пропадает.
    Кроме мультикомандной при включённой блокировке: она не кандидат и без
    эпиков — сначала команды заводят свои эпики.
    """
    lock_enabled = multi_team_lock_enabled(db)
    # Для сценария достаточно его работ и их родителей. Проверка наличия
    # дочерних задач в group_parents по-прежнему видит все команды.
    scope = None
    if items is not None:
        scope = {iid for item in items if item.issue
                 for iid in (item.issue_id, item.issue.parent_id) if iid}
        if not scope:
            return set()
    by_epics, excluded = _mode_groups(db, lock_enabled, scope)
    excluded |= {item.id for item, _ in by_epics if not item.included_in_planning}
    if items is not None:
        if lock_enabled:
            excluded.update(item.id for item in items if issue_is_multi_team(item.issue))
        return {item.id for item in items if item.id in excluded and
                not (item.issue and is_initiative_type(item.issue.issue_type))}
    if lock_enabled:
        excluded |= multi_team_backlog_ids(db)
    # Проект планирует каждая команда своей оценкой, в том числе мультикомандный.
    return excluded - project_rows(db)[0]


def mode_excludes_item(db: Session, item: BacklogItem) -> bool:
    """То же, что ``item.id in mode_excluded_backlog_ids(db)``, — по одной задаче.

    Смотрим задачу и её родителя. Есть ли у родителя дети, по-прежнему решает
    весь бэклог, но сам бэклог ради одной галочки «В план» не перебирается:
    на 7 тысячах строк полный отбор занимал около секунды на каждый клик.
    """
    issue = item.issue
    if issue is None or item.id in project_rows(db, item_id=item.id)[0]:
        return False
    lock_enabled = multi_team_lock_enabled(db)
    if lock_enabled and item.archived_at is None and issue_is_multi_team(issue):
        return True
    scope = [iid for iid in (issue.id, issue.parent_id) if iid]
    by_epics, excluded = _mode_groups(db, lock_enabled, scope)
    return item.id in excluded or any(
        parent.id == item.id and not parent.included_in_planning for parent, _ in by_epics
    )


def multi_team_backlog_ids(db: Session) -> set[str]:
    """BacklogItem.id мультикомандных задач активного бэклога."""
    rows = (
        db.query(BacklogItem.id, Issue)
        .join(Issue, BacklogItem.issue_id == Issue.id)
        .filter(BacklogItem.archived_at.is_(None), Issue.participating_teams.isnot(None))
        .all()
    )
    return {bid for bid, issue in rows if issue_is_multi_team(issue)}


def has_included_ancestor(db: Session, issue: Issue) -> bool:
    """True если у задачи есть предок (любой глубины), чей BacklogItem уже
    включён в утверждённый сценарий. Сам issue не считается."""
    if issue.parent_id is None:
        return False
    included_issue_ids = {
        iid
        for (iid,) in db.query(Issue.id)
        .join(BacklogItem, BacklogItem.issue_id == Issue.id)
        .join(ScenarioAllocation, ScenarioAllocation.backlog_item_id == BacklogItem.id)
        .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
        .filter(
            PlanningScenario.status == "approved",
            ScenarioAllocation.included_flag == True,  # noqa: E712
        )
        .distinct()
        .all()
    }
    if not included_issue_ids:
        return False
    cur_id: Optional[str] = issue.parent_id
    seen: set[str] = set()
    while cur_id and cur_id not in seen:
        seen.add(cur_id)
        if cur_id in included_issue_ids:
            return True
        cur_id = db.query(Issue.parent_id).filter(Issue.id == cur_id).scalar()
    return False


def apply_jira_assignee(
    item: BacklogItem,
    account_id: Optional[str],
    emp_by_account: Mapping[str, Employee],
) -> None:
    """Исполнитель строки бэклога из Jira — если его не выбрали в сценарии вручную.

    Ручной выбор держится, пока в Jira стоит тот же исполнитель, что и в
    момент выбора. Сменили исполнителя в Jira — выбор сбрасывается, строка
    снова следует за Jira.
    """
    account_id = account_id or None
    if item.assignee_manual:
        if account_id == (item.assignee_jira_account_at_choice or None):
            return
        item.assignee_manual = False
        item.assignee_jira_account_at_choice = None
    emp = emp_by_account.get(account_id) if account_id else None
    item.assignee_employee_id = emp.id if emp else None


def choose_assignee(item: BacklogItem, emp: Optional[Employee]) -> None:
    """Исполнитель строки выбран вручную — в сценарии или на бэклоге.

    Выбрали того, кто и так исполнитель в Jira, — строка снова следует за
    Jira. Иначе выбор ручной: обновление из Jira его не затрёт, пока там не
    сменят исполнителя, — запоминаем, кто стоит в Jira сейчас. У идеи без
    задачи Jira следовать не за чем — выбранный всегда ручной.
    """
    issue = item.issue
    jira_account = (issue.assignee_account_id or None) if issue is not None else None
    item.assignee_employee_id = emp.id if emp else None
    if issue is None:
        item.assignee_manual = emp is not None
    else:
        chosen_account = (emp.jira_account_id or None) if emp else None
        item.assignee_manual = chosen_account != jira_account
    item.assignee_jira_account_at_choice = jira_account if item.assignee_manual else None


def follow_jira_customer(db: Session, issue: Issue) -> None:
    """Заказчика сменили в Jira: ручной выбор снимается, строки снова следуют за Jira.

    Вызывает синк в момент, когда значение в карточке разошлось с сохранённым.
    """
    from app.models.project_stage import TeamProjectQuarter

    for item in db.query(BacklogItem).filter_by(issue_id=issue.id):
        item.customer, item.customer_manual = issue.customer_display_name, False
    for row in db.query(TeamProjectQuarter).filter(
        TeamProjectQuarter.project_id == issue.id, TeamProjectQuarter.customer.isnot(None),
    ):
        row.customer = None


def choose_customer(item: BacklogItem, value: Optional[str]) -> None:
    """Заказчик строки выбран вручную. Пусто или тот же, что в Jira, — строка следует за Jira."""
    jira = item.issue.customer_display_name if item.issue else None
    value = (value or "").strip() or None
    item.customer_manual = bool(value) and value != jira
    item.customer = value or jira


def stage_parent(issue: Issue) -> bool:
    """У инициативы без своей категории проект может быть заведен через эпик."""
    return (is_initiative_type(issue.issue_type) and not issue.assigned_category
            and issue.category in (None, "unfilled_worklog") and issue.status_category != "done"
            and not is_cancel_like(issue))


def project_stage_teams(db: Session, parents) -> dict[str, set[str]]:
    """Учитываем только проектные этапы, которые действительно есть в бэклоге."""
    if not parents:
        return {}
    teams: dict[str, set[str]] = {}
    for pid, team in (db.query(Issue.parent_id, Issue.team).join(BacklogItem, BacklogItem.issue_id == Issue.id)
                      .filter(Issue.parent_id.in_(parents), Issue.issue_type.in_(("Эпик", "Epic")),
                              Issue.category == BACKLOG_CATEGORY, Issue.team.isnot(None),
                              func.coalesce(Issue.status, "").notin_(CANCEL_STATUSES),
                              BacklogItem.archived_at.is_(None))):
        teams.setdefault(pid, set()).add(team)
    return teams


class BacklogService:
    """Sync BacklogItem records to Issue.category.

    Caller controls the transaction: ``sync_from_issue`` делает ``flush()``,
    но не коммитит — окончательный commit должен сделать вызвавший код.
    """

    def __init__(self, db: Session):
        self.db = db

    def sync_from_issue(self, issue: Issue, *, restore_project: bool = False) -> Optional[BacklogItem]:
        """Идемпотентно выравнивает BacklogItem с Issue по текущей категории.

        - ``category in TRACKED_CATEGORIES`` И статус НЕ cancel-like —
          create-or-update, перетягивает Jira-поля и сбрасывает
          ``archived_at``, кроме ручного архива проекта. При создании или разархивации —
          допроставляет allocations в draft-сценариях.
        - Иначе: если BacklogItem существует — проставляем ``archived_at=now()``
          и удаляем allocations из draft-сценариев (утверждённые — не трогаем).
          Если BacklogItem нет — ничего не делаем.

        Cancel-like статус («Отменено», «Rejected» и т.д.) считается архивом
        независимо от категории: Jira отметила задачу отменённой, тянуть её
        в планирование смысла нет.
        """
        existing = (
            self.db.query(BacklogItem).filter_by(issue_id=issue.id).one_or_none()
        )

        if is_initiative_type(issue.issue_type) and issue.category in TRACKED_CATEGORIES:
            # Статус Jira участвует в отборе. Ручной архив хранится отдельно от статуса:
            # повторный импорт не возвращает инициативу и не стирает отметки в черновиках.
            if is_cancel_like(issue) or (existing and existing.archived_at and not restore_project):
                return existing

        if (existing and existing.archived_at and existing.archived_manually and not restore_project
                and issue.category in TRACKED_CATEGORIES and not is_cancel_like(issue)):
            return existing

        derived = stage_parent(issue)
        if derived:
            # Категория инициативы в Jira остаётся прежней. Повторный импорт
            # не должен снимать с черновиков проект, заведённый через этап.
            if existing:
                if existing.archived_at is None:
                    existing.title = issue.summary
                    self.db.flush()
                return existing
            participants = {issue.team, *parse_participating_teams(issue.participating_teams)}
            if participants & project_stage_teams(self.db, [issue.id]).get(issue.id, set()):
                card = BacklogItem(issue_id=issue.id, project_id=issue.project_id, title=issue.summary,
                                   cost_type=issue.cost_type, impact=issue.impact, risk=issue.risk,
                                   customer=issue.customer_display_name)
                self.db.add(card)
                self.db.flush()
                return card
            return None

        if issue.category in TRACKED_CATEGORIES and not is_cancel_like(issue):
            is_new = existing is None
            was_archived = existing is not None and existing.archived_at is not None
            # Правила иерархии нужны только когда задача появляется в бэклоге.
            # Считаем до db.add — чтобы запрос не зацепил недозаполненный элемент.
            rules: list = []
            project_key = ""
            has_parent = issue.parent_id is not None
            if is_new or was_archived:
                rules = load_rules(self.db)
                project_key = issue.project.key if issue.project else ""
            if is_new:
                existing = BacklogItem(issue_id=issue.id)
                self.db.add(existing)
                existing.opo_analyst_ratio = 0.5
                # Дальше заказчика ведёт синк: follow_jira_customer при смене в Jira.
                existing.customer = issue.customer_display_name
                # Авто-маппинг приоритета из Jira только при создании.
                # Дальше PM управляет приоритетом вручную при планировании;
                # ресинки (approve / revert-to-draft / refresh) его не трогают.
                if not is_initiative_type(issue.issue_type) and not (
                    issue.parent_id and issue.issue_type in ("Эпик", "Epic")
                ):
                    existing.priority = _jira_priority_to_int(issue.priority)
                # Служебный эпик (Дискавери внутри RFA) по умолчанию не в плане:
                # его часы идут сверх родителя, PM включает его сам.
                if is_service_epic(
                    rules,
                    project_key=project_key,
                    issue_type=issue.issue_type or "",
                    has_parent=has_parent,
                ):
                    existing.included_in_planning = False
            existing.title = issue.summary
            existing.project_id = issue.project_id
            existing.estimate_analyst_hours = issue.planned_analyst_hours
            existing.estimate_dev_hours = issue.planned_dev_hours
            existing.estimate_qa_hours = issue.planned_qa_hours
            existing.estimate_opo_hours = issue.planned_opo_hours
            existing.impact = issue.impact
            existing.risk = issue.risk
            # Calendar duration: только заполненные значения из Jira перетирают
            # локальные. Пустое поле в Jira не сбрасывает ручную правку PM.
            # Сброс к Jira — через PATCH /backlog/{id} с явным null. Вовлечённость
            # из Jira не берём — она фиксируется в фазе ресурсного плана.
            for fld in (
                "duration_analyst_days", "duration_dev_days", "duration_qa_days", "duration_launch_days",
            ):
                jira_val = getattr(issue, fld, None)
                if jira_val is not None:
                    setattr(existing, fld, jira_val)
            total = sum(
                v or 0
                for v in (
                    existing.estimate_analyst_hours,
                    existing.estimate_dev_hours,
                    existing.estimate_qa_hours,
                    existing.estimate_opo_hours,
                )
            )
            existing.estimate_hours = total or None
            existing.archived_at = None
            existing.archived_manually = False
            self.db.flush()
            if (issue.parent_id and issue.issue_type in ("Эпик", "Epic")
                    and issue.category == BACKLOG_CATEGORY and issue.status_category != "done"):
                parent = self.db.get(Issue, issue.parent_id)
                if parent and stage_parent(parent):
                    self.sync_from_issue(parent)
            if is_new or was_archived:
                # Leaf-типы (OS/PMD) не пускаем в сценарии. Служебные эпики —
                # не leaf: их отсекает галочка «В план» в _ensure_draft_allocations.
                is_leaf = is_planning_leaf(
                    rules,
                    project_key=project_key,
                    issue_type=issue.issue_type or "",
                    has_parent=has_parent,
                )
                if not is_leaf:
                    self._ensure_draft_allocations(existing.id)
            return existing

        # Category left backlog OR cancel-like.
        if existing is None:
            return None
        if existing.archived_at is None:
            existing.archived_at = datetime.utcnow()
            self.db.flush()
        # Чистим draft-allocations безусловно — идемпотентно. Иначе элементы,
        # которые архивировали раньше (вручную кнопкой «В архив» или старой
        # версией этого кода без cancel-like ветки), остаются в сценариях
        # навсегда: на повторном sync_from_issue блок не входил, потому что
        # archived_at уже не None.
        self._remove_draft_allocations(existing.id)
        return None

    def _ensure_draft_allocations(self, item_id: str) -> None:
        """В каждом draft-сценарии, где нет allocation на этот элемент — добить.

        Идемпотентно: существующие allocation (например, с проставленными PM
        ``included_flag`` и ``planned_hours``) не трогаем.

        Не доливает allocation, если у связанной задачи есть предок, уже
        включённый в утверждённый сценарий: ребёнок утверждённой инициативы
        не должен повторно предлагаться к выбору.

        Не доливает, если у элемента снята галочка «В план».
        """
        item = self.db.query(BacklogItem).filter_by(id=item_id).one_or_none()
        # Все проверки — по одной задаче: вызов идёт на каждый клик «В план».
        projects, stages, orphans = project_rows(self.db, item_id=item_id)
        # Галочка «В план» снята — задача не кандидат ни в один черновик (кроме проекта).
        if item is not None and not item.included_in_planning and item_id not in projects:
            return
        # Этап планируется в составе проекта, эпик проекта без инициативы — нигде.
        if item_id in stages or item_id in orphans:
            return
        # Skip RFA-родителей в режиме «по эпикам» (контекст, не кандидат).
        if item is not None and mode_excludes_item(self.db, item):
            return
        # Skip descendants of approved-included ancestors.
        if item is not None and item.issue_id is not None:
            issue = self.db.get(Issue, item.issue_id)
            if issue is not None and has_included_ancestor(self.db, issue):
                return
        # Берём только draft-сценарии той же команды, что у задачи (или
        # сценарии без привязки к команде). Чужие команды — не наша забота.
        item_team = item.team if item is not None else None
        if item is not None and item.issue_id is not None:
            issue_for_team = self.db.get(Issue, item.issue_id)
            item_team = issue_for_team.team if issue_for_team is not None else None
        draft_q = self.db.query(PlanningScenario.id).filter(
            PlanningScenario.status == "draft"
        )
        if item is not None and item.issue_id is None and not item_team:
            return
        if item_team is not None:
            draft_q = draft_q.filter(
                or_(PlanningScenario.team.is_(None), PlanningScenario.team == item_team)
            )
        # Уже утверждённое не предлагаем повторно; проект — только в том же квартале.
        draft_scenario_ids = [
            sid for sid, year, quarter, team in draft_q.with_entities(
                PlanningScenario.id, PlanningScenario.year, PlanningScenario.quarter, PlanningScenario.team)
            if item_id not in approved_conflict_ids(self.db, year, quarter, projects, team, item_id=item_id)
        ]
        if not draft_scenario_ids:
            return
        existing_scenario_ids = {
            sid
            for (sid,) in self.db.query(ScenarioAllocation.scenario_id)
            .filter(ScenarioAllocation.backlog_item_id == item_id)
            .all()
        }
        for sid in draft_scenario_ids:
            if sid in existing_scenario_ids:
                continue
            # В конец списка сценария: max(sort_order) + 1.
            next_order = (
                self.db.query(func.max(ScenarioAllocation.sort_order))
                .filter(ScenarioAllocation.scenario_id == sid)
                .scalar()
                or 0.0
            ) + 1.0
            self.db.add(
                ScenarioAllocation(
                    scenario_id=sid,
                    backlog_item_id=item_id,
                    included_flag=False,
                    planned_hours=0,
                    sort_order=next_order,
                )
            )
        self.db.flush()

    def _remove_draft_allocations(self, item_id: str, period: Optional[tuple] = None) -> None:
        """Удалить allocations на этот элемент из всех draft-сценариев.

        Утверждённые сценарии не трогаем — у них уже зафиксирован состав.
        ``period`` — (год, квартал): только черновики этого квартала.
        """
        drafts = self.db.query(PlanningScenario.id).filter(PlanningScenario.status == "draft")
        if period is not None:
            drafts = drafts.filter(PlanningScenario.year == period[0], PlanningScenario.quarter == period[1])
        draft_scenario_ids = [sid for (sid,) in drafts.all()]
        if not draft_scenario_ids:
            return
        self.db.query(ScenarioAllocation).filter(
            ScenarioAllocation.backlog_item_id == item_id,
            ScenarioAllocation.scenario_id.in_(draft_scenario_ids),
        ).delete(synchronize_session=False)
        self.db.flush()


def switch_off_new_service_epics(db: Session, before: set[str]) -> set[str]:
    """Задачи, ставшие служебными эпиками после правки правил иерархии, —
    снять галочку «В план» и убрать из черновых сценариев.

    ``before`` — ``service_epic_backlog_ids`` до правки. Уже бывшие служебными
    не трогаем: их галочку PM мог поставить сам.
    """
    newly = service_epic_backlog_ids(db) - before
    switch_off_backlog_items(db, newly)
    return newly


def switch_off_backlog_items(db: Session, item_ids: set[str]) -> None:
    """Снять галочку «В план» у элементов и убрать их из черновых сценариев.

    Утверждённые сценарии не трогаем — у них уже зафиксирован состав.
    """
    if not item_ids:
        return
    ids = list(item_ids)
    draft_ids = db.query(PlanningScenario.id).filter(PlanningScenario.status == "draft")
    for start in range(0, len(ids), _IN_CHUNK):
        chunk = ids[start : start + _IN_CHUNK]
        db.query(BacklogItem).filter(BacklogItem.id.in_(chunk)).update(
            {BacklogItem.included_in_planning: False}, synchronize_session="fetch"
        )
        db.query(ScenarioAllocation).filter(
            ScenarioAllocation.backlog_item_id.in_(chunk),
            ScenarioAllocation.scenario_id.in_(draft_ids.scalar_subquery()),
        ).delete(synchronize_session=False)
    db.flush()


def switch_off_if_became_service_epic(
    db: Session,
    issue_id: str,
    before: tuple[str, str, bool],
    after: tuple[str, str, bool],
) -> bool:
    """Задача стала служебным эпиком (переехала под RFA, сменила тип или проект) —
    снять галочку «В план» и убрать из черновых сценариев.

    ``before`` / ``after`` — (ключ проекта, тип, есть ли родитель) до и после
    синка. Была служебной и осталась (переезд между RFA) — выбор PM не трогаем.
    Возвращает True, если что-то выключили.
    """
    rules = load_rules(db)
    if not any(r.require_parent and not r.is_container for r in rules):
        return False
    if is_service_epic(rules, *before) or not is_service_epic(rules, *after):
        return False
    item_ids = {
        bid
        for (bid,) in db.query(BacklogItem.id)
        .filter(BacklogItem.issue_id == issue_id, BacklogItem.included_in_planning.is_(True))
        .all()
    }
    switch_off_backlog_items(db, item_ids)
    return bool(item_ids)
