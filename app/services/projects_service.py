"""ProjectsService — агрегаты по проектам и утверждённым планам.

list_projects()      — список проектов с метриками для левой панели.
get_project_detail() — полная агрегация для правой панели.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Select, select, or_, and_, func
from sqlalchemy.orm import Session, joinedload

from app.models.issue import Issue
from app.models.worklog import Worklog
from app.models.employee import Employee
from app.models.category import Category
from app.models.scenario_allocation import ScenarioAllocation
from app.models.backlog_item import BacklogItem
from app.services import mgmt_hours
from app.services import subgroup_filter as sgf
from app.services import team_membership as tm
from app.services.plan_common import approved_period, chunked, quarter_bounds
from app.services.backlog_service import BACKLOG_CATEGORY, initiative_filter, is_initiative_type
from app.services.project_stages import linked_peers, project_roots
from app.services.stage_rules import project_only, research, resolved, project_epics
from app.models.project_stage import ProjectStage


def _display_category(issue: Issue) -> str:
    if is_initiative_type(issue.issue_type) and issue.category not in ("archive_target", "archive"):
        return BACKLOG_CATEGORY
    return issue.category or ""


def project_catalog():
    """Корни проектов, самостоятельные задачи и инициативы с проектными этапами."""
    return or_(
        Issue.category.in_((BACKLOG_CATEGORY, "archive_target")),
        and_(initiative_filter(), or_(Issue.category.is_(None), Issue.category == "unfilled_worklog"),
             Issue.id.in_(select(BacklogItem.issue_id).where(BacklogItem.archived_at.is_(None)))),
    )


@dataclass
class ProjectListItem:
    """Элемент списка проектов (левая панель)."""
    id: str
    key: str
    summary: str
    status: str
    status_category: Optional[str]
    category: str
    total_hours: float
    child_count: int
    employee_count: int
    period_start: Optional[datetime]
    period_end: Optional[datetime]
    rating_quality: Optional[int]
    rating_speed: Optional[int]
    rating_result: Optional[int]
    goals: Optional[str]
    planned_start_date: Optional[datetime]
    planned_end_date: Optional[datetime]


@dataclass
class CategoryBreakdown:
    """Разбивка часов по одной категории."""
    code: str
    label: str
    color: Optional[str]
    hours: float


@dataclass
class EmployeeBreakdown:
    """Разбивка часов по одному сотруднику."""
    employee_id: str
    name: str
    team: Optional[str]
    hours: float


@dataclass
class TopIssue:
    """Задача из поддерева с наибольшим количеством часов."""
    issue_id: str
    key: str
    summary: str
    status: str
    category: Optional[str]
    hours: float


@dataclass
class ProjectDetail:
    """Полный агрегат по одному проекту (правая панель)."""
    id: str
    key: str
    summary: str
    description: Optional[str]
    status: str
    status_category: Optional[str]
    category: str
    total_hours: float
    child_count: int
    employee_count: int
    period_start: Optional[datetime]
    period_end: Optional[datetime]
    weeks: Optional[float]
    rating_quality: Optional[int]
    rating_speed: Optional[int]
    rating_result: Optional[int]
    goals: Optional[str]
    planned_start_date: Optional[datetime]
    planned_end_date: Optional[datetime]
    categories: list[CategoryBreakdown] = field(default_factory=list)
    employees: list[EmployeeBreakdown] = field(default_factory=list)
    top_issues: list[TopIssue] = field(default_factory=list)
    stages: list[dict] = field(default_factory=list)
    mgmt_hours: float = 0.0
    issue_hours_by_key: list[tuple[str, float]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class ProjectsService:
    """Агрегирующий сервис для страницы /projects."""

    def __init__(self, db: Session) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def list_projects(
        self,
        *,
        team_filter: Optional[list[str]] = None,
        status_category: Optional[str] = None,
        category: Optional[str] = None,
        search: Optional[str] = None,
        year: Optional[int] = None,
        quarter: Optional[int] = None,
        subgroups: Optional[list[str]] = None,
    ) -> list[ProjectListItem]:
        """Список проектов с метриками.

        Без периода используем каталог, с периодом — состав утверждённого плана.
        """
        db = self._db
        whole_teams = sgf.unrestricted_teams(db, team_filter, subgroups)
        stmt = self._project_roots_stmt(
            team_filter=team_filter,
            status_category=status_category,
            category=category,
            search=search,
            year=year,
            quarter=quarter,
            subgroups=subgroups,
            whole_teams=whole_teams,
        )
        if stmt is None:
            return []

        roots: list[Issue] = db.execute(stmt).scalars().all()
        if not roots:
            return []

        roots, peers = project_roots(db, roots)
        root_ids = [r.id for r in roots]

        # Для каждого корня соберём все id поддерева одним обходом.
        trees = project_only(db, self._build_subtree_map(root_ids + list(peers.values())))
        subtree_map = {rid: trees[rid] | trees.get(peers.get(rid), set()) for rid in root_ids}
        bounds = quarter_bounds(year, quarter) if year and quarter else None

        # Соберём все id задач из всех поддеревьев.
        all_issue_ids = set()
        for ids in subtree_map.values():
            all_issue_ids.update(ids)

        # В квартальном режиме сами проекты уже отобраны по утверждению.
        # Факт под проектом сужается по группе работы. Участник без списаний
        # должен видеть свою часть плана даже при пустом поддереве.
        sg_clause = sgf.issue_clause(subgroups, whole_teams)
        if sg_clause is not None and all_issue_ids:
            in_subgroups = {
                r[0]
                for r in db.execute(
                    select(Issue.id).where(Issue.id.in_(all_issue_ids), sg_clause)
                ).all()
            }
            subtree_map = {
                rid: ids & in_subgroups for rid, ids in subtree_map.items()
            }
            if not bounds:
                roots = [r for r in roots if subtree_map[r.id]]
            all_issue_ids &= in_subgroups

        # Один запрос worklogs по всем задачам.
        wl_rows = (
            db.execute(
                select(
                    Worklog.issue_id,
                    Worklog.employee_id,
                    Worklog.hours,
                    Worklog.started_at,
                    Employee.team,
                )
                .join(Employee, Worklog.employee_id == Employee.id)
                .where(Worklog.issue_id.in_(all_issue_ids), mgmt_hours.not_mgmt(db))
            )
            .all()
        )

        # Группируем worklogs по issue_id.
        from collections import defaultdict
        wl_by_issue: dict[str, list] = defaultdict(list)
        for row in wl_rows:
            wl_by_issue[row.issue_id].append(row)

        # Задачи, где хоть один час списан человеком, состоявшим в выбранных
        # командах В ДЕНЬ списания (для legacy-фильтра ниже).
        team_issue_ids: set[str] = set()
        if team_filter and (year is None or quarter is None) and all_issue_ids:
            team_issue_ids = {
                r[0]
                for r in db.execute(
                    select(Worklog.issue_id)
                    .where(
                        Worklog.issue_id.in_(all_issue_ids),
                        mgmt_hours.not_mgmt(db),
                        tm.membership_on_column_exists(
                            team_filter, Worklog.employee_id, Worklog.started_at
                        ),
                    )
                    .distinct()
                ).all()
            }

        result: list[ProjectListItem] = []
        for root in roots:
            sub_ids = subtree_map[root.id]
            # Корень мог выпасть из своей же выборки — размер поддерева
            # считаем от того, что осталось.
            rows = [r for iid in sub_ids for r in wl_by_issue.get(iid, [])]

            if root.id in peers and bounds:
                rows = [r for r in rows if bounds[0] <= r.started_at.date() <= bounds[1]]

            # Worklog-based team filter — только в legacy-режиме (без year+quarter).
            # В approved-scenario mode team_filter уже применён к PlanningScenario.team.
            # Принадлежность автора берётся на дату списания: перевод человека
            # в другую команду не должен ни добавлять, ни отнимать проекты.
            if team_filter and (year is None or quarter is None):
                if not any(iid in team_issue_ids for iid in sub_ids):
                    continue

            total_hours = float(round(sum(r.hours for r in rows)))
            employees = {r.employee_id for r in rows}
            started_times = [r.started_at for r in rows]
            period_start = min(started_times) if started_times else None
            period_end = max(started_times) if started_times else None
            # child_count = размер поддерева минус сам корень
            child_count = len(sub_ids) - int(root.id in sub_ids)

            result.append(ProjectListItem(
                id=root.id,
                key=root.key,
                summary=root.summary,
                status=root.status,
                status_category=root.status_category,
                category=_display_category(root),
                total_hours=total_hours,
                child_count=child_count,
                employee_count=len(employees),
                period_start=period_start,
                period_end=period_end,
                rating_quality=root.rating_quality,
                rating_speed=root.rating_speed,
                rating_result=root.rating_result,
                goals=root.goals,
                planned_start_date=root.planned_start_date,
                planned_end_date=root.planned_end_date,
            ))

        return result

    def list_project_keys(
        self,
        *,
        team_filter: Optional[list[str]] = None,
        status_category: Optional[str] = None,
        category: Optional[str] = None,
        search: Optional[str] = None,
        year: Optional[int] = None,
        quarter: Optional[int] = None,
        subgroups: Optional[list[str]] = None,
    ) -> list[str]:
        """Ключи проектов по тем же фильтрам, что list_projects, без расчёта метрик.

        Нужен сводке портфеля (``ProjectPlanService.get_portfolio``): ей нужен
        только список ключей, а list_projects ради метрик карточек списка
        обходит поддеревья всех проектов и суммирует их ворклоги — сводка
        потом обходит те же поддеревья и ворклоги заново, дважды.

        Эквивалентность набору ``[i.key for i in list_projects(...)]``
        гарантирована только когда заданы оба ``year``/``quarter``: в этой
        ветке фильтр по команде применяется на уровне запроса, через команду
        утверждённого сценария (``PlanningScenario.team``), до всякого обхода
        ворклогов — поэтому набор ключей полностью определяется запросом
        корней. Без квартала team_filter в list_projects применяется
        постфактум, по авторам списаний уже обойдённого поддерева — лёгкого
        эквивалента для этой ветки нет, поэтому просто делегируем туда.
        """
        if year is None or quarter is None or subgroups:
            # С фильтром групп лёгкого пути нет: принадлежность группе живёт
            # на работах под инициативой, а не на самой инициативе.
            return [
                item.key
                for item in self.list_projects(
                    team_filter=team_filter,
                    status_category=status_category,
                    category=category,
                    search=search,
                    year=year,
                    quarter=quarter,
                    subgroups=subgroups,
                )
            ]

        stmt = self._project_roots_stmt(
            team_filter=team_filter,
            status_category=status_category,
            category=category,
            search=search,
            year=year,
            quarter=quarter,
        )
        if stmt is None:
            return []
        roots: list[Issue] = self._db.execute(stmt).scalars().all()
        roots, _ = project_roots(self._db, roots)
        return [r.key for r in roots]

    def get_project_detail(self, key: str) -> Optional[ProjectDetail]:
        """Полный агрегат по одному проекту.

        Возвращает None только если issue с таким ключом не найден.
        Скоуп «проектности» определяется списком (фильтр по сценарию или
        категории) — на уровне detail просто отдаём агрегаты по issue.
        """
        db = self._db

        root: Optional[Issue] = (
            db.execute(select(Issue).where(Issue.key == key))
            .scalars()
            .first()
        )
        if root is None:
            return None

        peer = linked_peers(db, [root.id]).get(root.id)
        trees = self._build_subtree_map([root.id, peer] if peer else [root.id])
        subtree_ids = set().union(*trees.values())

        # Worklogs всего поддерева с join сотрудника.
        wl_rows = (
            db.execute(
                select(
                    Worklog.issue_id,
                    Worklog.employee_id,
                    Worklog.hours,
                    Worklog.started_at,
                    Employee.display_name,
                    Employee.team,
                    mgmt_hours.is_mgmt(db).label("mgmt"),
                )
                .join(Employee, Worklog.employee_id == Employee.id)
                .where(Worklog.issue_id.in_(subtree_ids))
            )
            .all()
        )
        # Распределённые часы управления — не факт проекта: показываем отдельно.
        mgmt_rows = [r for r in wl_rows if r.mgmt]
        wl_rows = [r for r in wl_rows if not r.mgmt]
        mgmt_total = sum(r.hours for r in mgmt_rows)

        research_ids=research(db)
        stages = []
        candidates=db.query(Issue, ProjectStage).outerjoin(
            ProjectStage, ProjectStage.issue_id == Issue.id
        ).filter(Issue.id.in_(list(trees))).order_by(Issue.key).all()
        eligible=project_epics(db,[epic for epic,_ in candidates])
        for epic,stage in candidates:
            if epic.id not in eligible:
                continue
            kind=resolved(epic,stage)
            if not kind:
                continue
            quarters = {}
            separate = included = 0.0
            for row in wl_rows:
                if row.issue_id not in trees[epic.id]:
                    continue
                if row.issue_id in research_ids:
                    if not research_ids[row.issue_id]:
                        separate+=row.hours
                        continue
                    included+=row.hours
                stamp = row.started_at
                label = f"{stamp.year}-Q{(stamp.month - 1) // 3 + 1}"
                quarters[label] = quarters.get(label, 0) + row.hours
            mgmt = sum(r.hours for r in mgmt_rows if r.issue_id in trees[epic.id])
            stages.append(dict(key=epic.key, kind=kind, quarters=quarters,
                               separate=round(separate,2), included=round(included,2),
                               mgmt=round(mgmt,2)))
        wl_rows=[r for r in wl_rows if research_ids.get(r.issue_id,True)]

        # Часы по сотрудникам.
        from collections import defaultdict
        emp_hours: dict[str, float] = defaultdict(float)
        emp_meta: dict[str, tuple[str, Optional[str]]] = {}
        emp_last_day: dict[str, date] = {}
        started_times: list[datetime] = []

        for row in wl_rows:
            emp_hours[row.employee_id] += row.hours
            emp_meta[row.employee_id] = (row.display_name, row.team)
            started_times.append(row.started_at)
            day = row.started_at.date()
            if day > emp_last_day.get(row.employee_id, date.min):
                emp_last_day[row.employee_id] = day

        # Подпись команды — та, в которой человек состоял в день последнего
        # списания по проекту, а не сегодняшняя: переведённый в другую команду
        # не должен задним числом переписывать историю проекта.
        membership = tm.membership_rows(db, list(emp_hours.keys()))
        for emp_id, (name, current_team) in list(emp_meta.items()):
            on_day = tm.team_on_day(
                membership.get(emp_id, []), emp_last_day[emp_id]
            )
            emp_meta[emp_id] = (name, on_day or current_team)

        total_hours = float(round(sum(emp_hours.values())))
        period_start = min(started_times) if started_times else None
        period_end = max(started_times) if started_times else None

        weeks: Optional[float] = None
        if period_start and period_end:
            days = (period_end - period_start).days
            weeks = round(days / 7.0, 1)

        # Часы по категориям (категория берётся с issue, а не с worklog).
        # Загружаем issues поддерева.
        sub_issues: list[Issue] = (
            db.execute(
                select(Issue).where(Issue.id.in_(subtree_ids))
            )
            .scalars()
            .all()
        )
        issue_category_map = {iss.id: iss.category for iss in sub_issues}

        cat_hours: dict[str, float] = defaultdict(float)
        for row in wl_rows:
            cat_code = issue_category_map.get(row.issue_id) or "uncategorized"
            cat_hours[cat_code] += row.hours

        # Загружаем метаданные категорий одним запросом.
        known_codes = list(cat_hours.keys())
        cat_objs: list[Category] = (
            db.execute(
                select(Category).where(Category.code.in_(known_codes))
            )
            .scalars()
            .all()
        )
        cat_meta: dict[str, tuple[str, Optional[str]]] = {
            c.code: (c.label, c.color) for c in cat_objs
        }

        categories = sorted(
            [
                CategoryBreakdown(
                    code=code,
                    label=cat_meta.get(code, ("Без категории" if code == "uncategorized" else code,))[0],
                    color=cat_meta.get(code, (None, None))[1] if code in cat_meta else None,
                    hours=float(round(hours)),
                )
                for code, hours in cat_hours.items()
            ],
            key=lambda c: c.hours,
            reverse=True,
        )

        # Сотрудники, отсортированные по часам desc.
        employees = sorted(
            [
                EmployeeBreakdown(
                    employee_id=eid,
                    name=emp_meta[eid][0],
                    team=emp_meta[eid][1],
                    hours=float(round(hours)),
                )
                for eid, hours in emp_hours.items()
            ],
            key=lambda e: e.hours,
            reverse=True,
        )

        # Top-5 задач по часам (только задачи с worklogs).
        issue_hours: dict[str, float] = defaultdict(float)
        for row in wl_rows:
            issue_hours[row.issue_id] += row.hours

        top_issue_map = {iss.id: iss for iss in sub_issues}
        top_issue_ids = sorted(issue_hours, key=lambda k: issue_hours[k], reverse=True)[:5]
        top_issues = [
            TopIssue(
                issue_id=iid,
                key=top_issue_map[iid].key,
                summary=top_issue_map[iid].summary,
                status=top_issue_map[iid].status,
                category=top_issue_map[iid].category,
                hours=float(round(issue_hours[iid])),
            )
            for iid in top_issue_ids
            if iid in top_issue_map
        ]

        # Полный список часов по всем задачам (для AI work_breakdown).
        issue_hours_by_key = [
            (top_issue_map[iid].key, float(round(issue_hours[iid])))
            for iid in issue_hours
            if iid in top_issue_map
        ]

        return ProjectDetail(
            id=root.id,
            key=root.key,
            summary=root.summary,
            description=root.description,
            status=root.status,
            status_category=root.status_category,
            category=_display_category(root),
            total_hours=total_hours,
            child_count=len(subtree_ids) - 1,
            employee_count=len(emp_hours),
            period_start=period_start,
            period_end=period_end,
            weeks=weeks,
            rating_quality=root.rating_quality,
            rating_speed=root.rating_speed,
            rating_result=root.rating_result,
            goals=root.goals,
            planned_start_date=root.planned_start_date,
            planned_end_date=root.planned_end_date,
            categories=categories,
            employees=employees,
            top_issues=top_issues,
            issue_hours_by_key=issue_hours_by_key,
            stages=stages,
            mgmt_hours=round(mgmt_total, 2),
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _collect_subtree(self, root_id: str) -> set[str]:
        """Рекурсивный обход поддерева через parent_id.

        Возвращает set id всех issues включая корень.
        """
        visited: set[str] = set()
        queue = [root_id]
        while queue:
            current = queue.pop()
            if current in visited:
                continue
            visited.add(current)
            children = self._db.execute(
                select(Issue.id).where(Issue.parent_id == current)
            ).scalars().all()
            queue.extend(children)
        return visited

    def _build_subtree_map(self, root_ids: list[str]) -> dict[str, set[str]]:
        """Строит subtree для нескольких корней.

        Спускается от корней по уровням (запрос по индексу parent_id на
        уровень) — читаются только задачи поддеревьев, а не вся таблица.
        Корни могут быть вложены друг в друга: каждый получает своё
        поддерево целиком.
        """
        from collections import defaultdict
        children_of: dict[str, list[str]] = defaultdict(list)
        fetched: set[str] = set()
        frontier = list(dict.fromkeys(root_ids))
        while frontier:
            fetched.update(frontier)
            nxt: list[str] = []
            for part in chunked(frontier):
                for iid, pid in self._db.execute(
                    select(Issue.id, Issue.parent_id).where(Issue.parent_id.in_(part))
                ).all():
                    children_of[pid].append(iid)
                    if iid not in fetched:
                        nxt.append(iid)
            frontier = list(dict.fromkeys(nxt))

        result: dict[str, set[str]] = {}
        for root_id in root_ids:
            visited: set[str] = set()
            queue = [root_id]
            while queue:
                current = queue.pop()
                if current in visited:
                    continue
                visited.add(current)
                queue.extend(children_of[current])
            result[root_id] = visited

        return result

    def _project_roots_stmt(
        self,
        *,
        team_filter: Optional[list[str]],
        status_category: Optional[str],
        category: Optional[str],
        search: Optional[str],
        year: Optional[int],
        quarter: Optional[int],
        subgroups: Optional[list[str]] = None,
        whole_teams: Optional[set[str]] = None,
    ) -> Optional[Select]:
        """Запрос корней-проектов — общий для list_projects и list_project_keys.

        Вынесен отдельно, чтобы условия фильтрации не разъезжались между
        двумя методами. Без периода — корни каталога проектов. С year+quarter:
        только задачи, утверждённые (included_flag=True) в approved scenario
        для данного квартала — команда фильтруется здесь же, через
        PlanningScenario.team (новые задачи без worklogs не должны отсекаться
        worklog-фильтром по команде).

        ``team_filter`` полностью применяется внутри запроса только в ветке
        с кварталом (через PlanningScenario.team, см. выше). Без квартала
        сюда он не попадает вовсе — list_projects накладывает его сам,
        постфактум, по авторам списаний уже обойдённого поддерева.

        None — точный сигнал «результат пуст» (нет подходящего сценария или
        в нём нет ни одной аллокации), без выполнения запроса по Issue.
        """
        db = self._db

        if year is not None and quarter is not None:
            scenario_teams = {s.id: s.team for s in approved_period(db, year, quarter, team_filter)}
            if not scenario_teams:
                return None
            approved = select(ScenarioAllocation).where(
                ScenarioAllocation.scenario_id.in_(list(scenario_teams)),
                ScenarioAllocation.included_flag.is_(True),
            )
            if subgroups:
                rows = db.scalars(approved.options(
                    joinedload(ScenarioAllocation.backlog_item).joinedload(BacklogItem.issue)
                )).all()
                visible = sgf.approved_group_hours(db, rows, scenario_teams, subgroups, whole_teams or set())
                approved_set = {a.backlog_item.issue_id for a in rows if a.id in visible and a.backlog_item.issue_id}
            else:
                approved_set = set(db.scalars(
                    approved.join(BacklogItem).with_only_columns(BacklogItem.issue_id)
                    .where(BacklogItem.issue_id.is_not(None))
                ))
            if not approved_set:
                return None

            # parent_id НЕ ограничиваем: утверждённый allocation сам по себе
            # делает issue «проектом квартала», даже если в Jira-иерархии у
            # него есть родитель (Initiative и т.п.).
            stmt = select(Issue).where(Issue.id.in_(approved_set))
        else:
            # Загружаем все «проектные» issues (корни иерархии).
            stmt = (
                select(Issue)
                .where(
                    project_catalog(),
                    Issue.parent_id.is_(None),
                )
            )
        if status_category:
            stmt = stmt.where(Issue.status_category == status_category)
        if category == BACKLOG_CATEGORY:
            stmt = stmt.where(or_(
                Issue.category == BACKLOG_CATEGORY,
                and_(initiative_filter(), ~func.coalesce(Issue.category, "").in_(("archive", "archive_target"))),
            ))
        elif category:
            stmt = stmt.where(Issue.category == category)
        if search:
            like = f"%{search}%"
            stmt = stmt.where(
                Issue.summary.ilike(like) | Issue.key.ilike(like)
            )
        return stmt
