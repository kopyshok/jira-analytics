"""Сервис определения категории задачи по иерархии и правилам.

Приоритет определения категории:
1. Явное переопределение задачи (CategoryOverride)
2. Ближайший настроенный корневой эпик/задача (ScopeRoot) — идём вверх по parent_id
3. Правила качества данных (применяются к worklog)
4. Категория «незаполненные / сомнительные worklog» (fallback)
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import Session

from app.models import (
    CategoryOverride,
    Issue,
    ScopeRoot,
    Worklog,
    WorklogQualityRule,
)
from app.services.categories import MappingSource, UNFILLED_WORKLOG_CODE


DEFAULT_MIN_COMMENT_LENGTH = 5
MIN_COMMENT_LENGTH_RULE_CODE = "min_comment_length"


@dataclass
class CategoryResolution:
    """Результат резолвинга категории для задачи или worklog."""

    category_code: str
    source: str  # MappingSource
    source_entity_key: Optional[str] = None  # Ключ задачи-источника (для scope_root)


class CategoryResolver:
    """Резолвер категории задачи.

    Кэширует scope_roots и overrides в памяти на время работы экземпляра,
    чтобы не ходить в БД за каждой задачей.
    """

    def __init__(self, db: Session):
        self.db = db
        self._overrides: dict[str, str] = {}          # jira_issue_key -> category_code
        self._roots_by_key: dict[str, str] = {}       # jira_issue_key -> category_code
        self._min_comment_length: int = DEFAULT_MIN_COMMENT_LENGTH
        self._loaded = False

    def _load_caches(self) -> None:
        """Загрузить scope_roots, category_overrides и worklog_quality_rules."""
        if self._loaded:
            return

        overrides = self.db.query(CategoryOverride).all()
        self._overrides = {o.jira_issue_key: o.category_code for o in overrides}

        roots = (
            self.db.query(ScopeRoot)
            .filter(ScopeRoot.is_enabled == True)  # noqa: E712
            .all()
        )
        self._roots_by_key = {r.jira_issue_key: r.category_code for r in roots}

        min_len_rule = (
            self.db.query(WorklogQualityRule)
            .filter(
                WorklogQualityRule.rule_code == MIN_COMMENT_LENGTH_RULE_CODE,
                WorklogQualityRule.is_enabled == True,  # noqa: E712
            )
            .first()
        )
        if min_len_rule and min_len_rule.threshold_value is not None:
            self._min_comment_length = int(min_len_rule.threshold_value)
        else:
            self._min_comment_length = DEFAULT_MIN_COMMENT_LENGTH

        self._loaded = True

    def _own_resolution(self, key: str, assigned: Optional[str]) -> Optional[CategoryResolution]:
        """Категория, заданная на самой задаче: назначение → переопределение → scope root."""
        if assigned:
            return CategoryResolution(assigned, MappingSource.ASSIGNED, key)
        if key in self._overrides:
            return CategoryResolution(self._overrides[key], MappingSource.OVERRIDE, key)
        if key in self._roots_by_key:
            return CategoryResolution(self._roots_by_key[key], MappingSource.SCOPE_ROOT, key)
        return None

    def resolve_for_issue(self, issue: Issue) -> CategoryResolution:
        """Определить категорию для задачи.

        Идём от задачи вверх по родителям; на каждом уровне:
        1. assigned_category
        2. Явное переопределение (CategoryOverride)
        3. Scope root
        Никто не ответил — fallback «незаполненные / сомнительные».
        """
        self._load_caches()

        current: Optional[Issue] = issue
        visited: set[str] = set()
        while current is not None and current.id not in visited:
            visited.add(current.id)
            own = self._own_resolution(current.key, current.assigned_category)
            if own is not None:
                return own
            current = self.db.get(Issue, current.parent_id) if current.parent_id else None

        return CategoryResolution(
            category_code=UNFILLED_WORKLOG_CODE,
            source=MappingSource.FALLBACK,
        )

    def resolve_all(self) -> dict[str, CategoryResolution]:
        """Категории всех задач разом: ``{issue_id: resolution}`` — один запрос
        вместо обращения к базе за каждым предком каждой задачи.

        Снимок на момент вызова: для массового пересчёта, не для кэша.
        """
        return self.resolve_tree({
            iid: (key, parent_id, assigned)
            for iid, key, parent_id, assigned in self.db.query(
                Issue.id, Issue.key, Issue.parent_id, Issue.assigned_category
            )
        })

    def resolve_tree(
        self, tree: Mapping[str, tuple[str, Optional[str], Optional[str]]]
    ) -> dict[str, CategoryResolution]:
        """Та же лесенка, что в ``resolve_for_issue``, по дереву в памяти.

        ``tree`` — ``{issue_id: (key, parent_id, assigned_category)}`` по всем
        задачам. Ответ общий для задачи и её потомков до первого своего ответа,
        поэтому каждая задача проходится один раз.
        """
        self._load_caches()
        fallback = CategoryResolution(UNFILLED_WORKLOG_CODE, MappingSource.FALLBACK)
        resolved: dict[str, CategoryResolution] = {}
        for start in tree:
            path: list[str] = []
            on_path: set[str] = set()
            result = fallback
            current: Optional[str] = start
            # Цикл в иерархии обрывает обход так же, как visited выше.
            while current is not None and current in tree and current not in on_path:
                if current in resolved:
                    result = resolved[current]
                    break
                path.append(current)
                on_path.add(current)
                key, parent_id, assigned = tree[current]
                own = self._own_resolution(key, assigned)
                if own is not None:
                    result = own
                    break
                current = parent_id
            for iid in path:
                resolved[iid] = result
        return resolved

    def resolve_inherited_for_issue(self, issue: Issue) -> CategoryResolution:
        """Категория, которую задача получает ОТ РОДИТЕЛЯ — без учёта своей
        назначенной категории. Используется для детекта значимого переезда.

        Если родителя нет — fallback-код (стабильная точка отсчёта).
        """
        self._load_caches()
        if not issue.parent_id:
            return CategoryResolution(
                category_code=UNFILLED_WORKLOG_CODE,
                source=MappingSource.FALLBACK,
            )
        parent = self.db.get(Issue, issue.parent_id)
        if parent is None:
            return CategoryResolution(
                category_code=UNFILLED_WORKLOG_CODE,
                source=MappingSource.FALLBACK,
            )
        return self.resolve_for_issue(parent)

    def comment_too_short(
        self, comment_text: Optional[str], min_comment_length: Optional[int] = None
    ) -> bool:
        """Правило качества: комментарий списания пустой или короче порога."""
        self._load_caches()
        threshold = (
            min_comment_length
            if min_comment_length is not None
            else self._min_comment_length
        )
        return len((comment_text or "").strip()) < threshold

    def resolve_for_worklog(
        self,
        worklog: Worklog,
        min_comment_length: Optional[int] = None,
    ) -> CategoryResolution:
        """Определить категорию для worklog.

        Сначала применяет правила качества: если комментарий отсутствует
        или слишком короткий, worklog попадает в «сомнительные».
        Иначе использует категорию задачи.

        Порог длины комментария берётся из таблицы ``worklog_quality_rules``
        (rule_code=``min_comment_length``). Аргумент ``min_comment_length``
        оставлен как override для тестов и вызовов ad-hoc.
        """
        if self.comment_too_short(worklog.comment_text, min_comment_length):
            return CategoryResolution(
                category_code=UNFILLED_WORKLOG_CODE,
                source=MappingSource.QUALITY_RULE,
            )

        # Иначе — категория задачи
        if worklog.issue:
            return self.resolve_for_issue(worklog.issue)

        return CategoryResolution(
            category_code=UNFILLED_WORKLOG_CODE,
            source=MappingSource.FALLBACK,
        )


def reset_parent_context(
    resolver_db: Session,
    issue: "Issue",
    resolver: "CategoryResolver",
) -> None:
    """Сбросить пометку переезда и сдвинуть точку отсчёта на текущий контекст.

    Вызывается из всех точек подтверждения категории: после подтверждения
    «откуда / была» больше не актуально, новая база = текущая категория от
    родителя.
    """
    from app.models import Issue as _Issue

    issue.parent_changed = False
    issue.category_context = resolver.resolve_inherited_for_issue(issue).category_code
    parent = resolver_db.get(_Issue, issue.parent_id) if issue.parent_id else None
    issue.category_context_key = parent.key if parent else None


def effective_category_with_ancestors(
    resolver: "CategoryResolver",
    issue: "Issue",
    pending: dict[str, str | None],
) -> str | None:
    """Вернуть эффективную категорию задачи: pending override → own assigned → ближайший
    предок с assigned_category. Используется server-side для tab-routing задач.

    pending — клиентский патч {issue_id: category_code | None}. Передаётся
    фронтом в запрос tree/roots, чтобы клик «Сохранить» не требовал refetch.
    """
    from app.models import Issue
    sess = resolver.db

    if issue.id in pending:
        own = pending[issue.id]
        if own is not None:
            return own

    if not (issue.category_verified or False):
        return None

    if issue.assigned_category:
        return issue.assigned_category

    current_parent_id = issue.parent_id
    for _ in range(20):
        if not current_parent_id:
            return None
        if current_parent_id in pending:
            pcode = pending[current_parent_id]
            if pcode is not None:
                return pcode
        parent = sess.get(Issue, current_parent_id)
        if not parent:
            return None
        if parent.assigned_category:
            return parent.assigned_category
        current_parent_id = parent.parent_id
    return None
