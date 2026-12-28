"""Сервис массового пересчёта категорий.

Применяет правила резолвинга ко всем задачам и worklog,
обновляет denormalized поле Issue.category и таблицу category_mappings.
"""

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models import BacklogItem, Issue, Worklog, CategoryMapping
from app.repositories.base import BaseRepository
from app.services.backlog_service import BacklogService, TRACKED_CATEGORIES, approved_included_backlog_ids
from app.services.categories import MappingSource, UNFILLED_WORKLOG_CODE
from app.services.category_resolver import CategoryResolution, CategoryResolver
from app.services.subgroup_resolver import SubgroupResolver


logger = logging.getLogger("jira_analytics.mapping")

# Максимум значений в одном условии IN. SQLite не принимает больше 32766
# подстановок на запрос; берём с запасом, чтобы условие с запасом влезало
# вместе с остальными параметрами.
_IN_CHUNK = 5000

_ARCHIVE_CODES = ("archive", "archive_target")


def _closable_card_issue_ids(db: Session) -> set[str]:
    """Задачи с открытой карточкой планирования, которую можно закрыть.

    Карточки, входящие в утверждённые сценарии, не трогаем: состав
    утверждённого плана зафиксирован.
    """
    approved = approved_included_backlog_ids(db)
    return {
        issue_id
        for issue_id, card_id in db.query(BacklogItem.issue_id, BacklogItem.id)
        .filter(BacklogItem.archived_at.is_(None), BacklogItem.issue_id.isnot(None))
        .all()
        if card_id not in approved
    }


def close_open_card_of_archived(db: Session, issue: Issue) -> None:
    """Задача ушла в архив (например, отменена в Jira) — закрыть её карточку
    тем же путём, что и ручное архивирование."""
    if issue.id in _closable_card_issue_ids(db):
        BacklogService(db).sync_from_issue(issue)


class MappingStats:
    """Статистика пересчёта мэппинга."""

    def __init__(self):
        self.issues_processed = 0
        self.worklogs_processed = 0
        self.mappings_created = 0
        self.mappings_updated = 0
        self.started_at = datetime.utcnow()
        self.finished_at: Optional[datetime] = None

    def finish(self):
        self.finished_at = datetime.utcnow()

    @property
    def duration_seconds(self) -> float:
        end = self.finished_at or datetime.utcnow()
        return (end - self.started_at).total_seconds()

    def to_dict(self) -> dict:
        return {
            "issues_processed": self.issues_processed,
            "worklogs_processed": self.worklogs_processed,
            "mappings_created": self.mappings_created,
            "mappings_updated": self.mappings_updated,
            "duration_seconds": self.duration_seconds,
        }


class MappingService:
    """Сервис пересчёта категорий для задач и worklog."""

    def __init__(self, db: Session):
        self.db = db
        self.resolver = CategoryResolver(db)
        self.mapping_repo = BaseRepository(CategoryMapping, db)
        self.stats = MappingStats()

    def _upsert_mapping(
        self,
        entity_type: str,
        entity_id: str,
        category: str,
        source_rule: str,
        cache: dict,
    ) -> None:
        """Создать или обновить запись в category_mappings.

        ``cache`` — заранее прочитанные записи ``{(type, entity_id): mapping}``,
        чтобы не ходить в базу за каждой задачей. Новые записи добавляются в него.
        """
        existing = cache.get((entity_type, entity_id))
        if existing:
            if (
                existing.category != category
                or existing.source_rule != source_rule
            ):
                existing.category = category
                existing.source_rule = source_rule
                self.stats.mappings_updated += 1
        else:
            mapping = CategoryMapping(
                entity_type=entity_type,
                entity_id=entity_id,
                category=category,
                source_rule=source_rule,
            )
            self.db.add(mapping)
            self.stats.mappings_created += 1
            cache[(entity_type, entity_id)] = mapping

    def _sync_mappings(
        self, entity_type: str, wanted: Iterable[tuple[str, CategoryResolution]]
    ) -> int:
        """Привести category_mappings одного типа к рассчитанным категориям.

        ``wanted`` — пары (id сущности, категория). Существующие записи читаем
        лёгкими строками и поднимаем объектами только расходящиеся: на сотнях
        тысяч записей отличий обычно единицы. Возвращает число сущностей.
        """
        existing = {
            entity_id: (mapping_id, category, source_rule)
            for entity_id, mapping_id, category, source_rule in self.db.query(
                CategoryMapping.entity_id,
                CategoryMapping.id,
                CategoryMapping.category,
                CategoryMapping.source_rule,
            ).filter(CategoryMapping.entity_type == entity_type)
        }
        created: list[tuple[str, CategoryResolution]] = []
        updated: dict[str, CategoryResolution] = {}  # id записи -> новая категория
        count = 0
        for entity_id, resolution in wanted:
            count += 1
            row = existing.get(entity_id)
            if row is None:
                created.append((entity_id, resolution))
            elif row[1] != resolution.category_code or row[2] != resolution.source:
                updated[row[0]] = resolution

        mapping_ids = list(updated)
        for start in range(0, len(mapping_ids), _IN_CHUNK):
            chunk = mapping_ids[start:start + _IN_CHUNK]
            for mapping in self.db.query(CategoryMapping).filter(CategoryMapping.id.in_(chunk)):
                mapping.category = updated[mapping.id].category_code
                mapping.source_rule = updated[mapping.id].source
            self.db.flush()
        for start in range(0, len(created), _IN_CHUNK):
            self.db.add_all(
                CategoryMapping(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    category=resolution.category_code,
                    source_rule=resolution.source,
                )
                for entity_id, resolution in created[start:start + _IN_CHUNK]
            )
            self.db.flush()
        self.stats.mappings_updated += len(updated)
        self.stats.mappings_created += len(created)
        return count

    @staticmethod
    def _context_assignments(issue: Any, inherited: str, parent_key: Optional[str]) -> dict[str, Any]:
        """Что детект переезда к другому родителю записывает в задачу.

        Значимый переезд — смена категории от родителя относительно
        зафиксированной точки отсчёта. ``issue`` — задача или лёгкая строка
        с теми же полями: по строке решаем, нужно ли вообще поднимать задачу.
        """
        if not bool(issue.include_in_analysis):
            out: dict[str, Any] = {"category_context": inherited, "category_context_key": parent_key}
            if issue.parent_changed:
                out["parent_changed"] = False
            return out
        if issue.category_context is None:
            # Первая встреча — тихо инициализируем, без пометки.
            return {"category_context": inherited, "category_context_key": parent_key}
        if issue.category_verified and inherited != issue.category_context:
            # Группа наследуется от родителя так же, как категория, — значит
            # переезд возвращает на переподтверждение и её.
            # category_context / _key оставляем как «откуда / была».
            return {"parent_changed": True, "category_verified": False, "subgroup_verified": False}
        return {}

    def recalculate_issues(self) -> int:
        """Пересчитать категории всех задач.

        Обновляет denormalized поле Issue.category и category_mappings.
        Для задач, у которых категория РЕАЛЬНО поменялась, дополнительно
        вызывает ``BacklogService.sync_from_issue`` — это гарантирует, что
        после полного Jira-синка бэклог автоматически приводится в
        соответствие с новыми категориями (создаются BacklogItem для
        новых ``initiatives_rfa``, удаляются для ушедших).

        Категории считаются по дереву в памяти, а объектами поднимаются только
        задачи, в которые есть что записать или у которых надо выровнять
        карточку: на установившейся базе это несколько процентов задач.
        """
        logger.info("Recalculating categories for all issues...")

        # Читаем колонками, мимо объектов сессии: несохранённое — сначала в базу.
        self.db.flush()
        rows = self.db.query(
            Issue.id,
            Issue.key,
            Issue.parent_id,
            Issue.assigned_category,
            Issue.category,
            Issue.include_in_analysis,
            Issue.category_context,
            Issue.category_context_key,
            Issue.parent_changed,
            Issue.category_verified,
            Issue.subgroup_verified,
        ).all()
        key_by_id = {r.id: r.key for r in rows}
        resolved = self.resolver.resolve_tree(
            {r.id: (r.key, r.parent_id, r.assigned_category) for r in rows}
        )
        self._sync_mappings("issue", ((r.id, resolved[r.id]) for r in rows))

        backlog = BacklogService(self.db)
        closable = _closable_card_issue_ids(self.db)

        def inherited_code(parent_id: Optional[str]) -> str:
            # Категория от родителя; родителя нет — fallback (стабильная точка отсчёта).
            parent = resolved.get(parent_id) if parent_id else None
            return parent.category_code if parent else UNFILLED_WORKLOG_CODE

        def needs_card_sync(issue_id: str, category_changed: bool, code: str) -> bool:
            # Синкаем BacklogItem:
            #  - при смене категории (archive/restore + create);
            #  - либо если задача в TRACKED_CATEGORIES — чтобы Jira-поля
            #    (часы, involvement, длительности, приоритет) доезжали до
            #    реестра инициатив при каждом синке, а не только при первом
            #    попадании в категорию.
            # Архив без смены категории (отмена в Jira) — карточку закрываем тоже.
            return (
                category_changed
                or code in TRACKED_CATEGORIES
                or (code in _ARCHIVE_CODES and issue_id in closable)
            )

        def has_work(r: Any) -> bool:
            code = resolved[r.id].category_code
            if needs_card_sync(r.id, r.category != code, code):
                return True
            assignments = self._context_assignments(r, inherited_code(r.parent_id), key_by_id.get(r.parent_id))
            return any(getattr(r, attr) != value for attr, value in assignments.items())

        todo = [r.id for r in rows if has_work(r)]
        todo_ids = set(todo)
        loaded: dict[str, Issue] = {}
        next_chunk = 0

        # Порядок задач и точки сброса в базу — как при сплошном проходе:
        # выравнивание карточек читает базу и должно видеть ту же картину.
        for count, r in enumerate(rows, start=1):
            if r.id in todo_ids:
                if r.id not in loaded:
                    chunk = todo[next_chunk:next_chunk + _IN_CHUNK]
                    next_chunk += len(chunk)
                    loaded = {i.id: i for i in self.db.query(Issue).filter(Issue.id.in_(chunk))}
                issue = loaded[r.id]
                code = resolved[r.id].category_code

                # Обновляем denormalized поле
                category_changed = issue.category != code
                if category_changed:
                    issue.category = code

                if needs_card_sync(issue.id, category_changed, code):
                    backlog.sync_from_issue(issue, restore_project=category_changed)

                assignments = self._context_assignments(
                    issue, inherited_code(issue.parent_id), key_by_id.get(issue.parent_id)
                )
                for attr, value in assignments.items():
                    setattr(issue, attr, value)

            if count % 100 == 0:
                self.db.flush()

        self.stats.issues_processed = len(rows)
        self.db.commit()
        logger.info(f"Issue categories recalculated: {len(rows)}")
        return len(rows)

    def recalculate_worklogs(self) -> int:
        """Пересчитать категории для worklog.

        Применяет правила качества к каждому worklog
        и создаёт записи в category_mappings.
        """
        logger.info("Recalculating categories for worklogs...")

        self.db.flush()
        resolved = self.resolver.resolve_all()
        quality = CategoryResolution(UNFILLED_WORKLOG_CODE, MappingSource.QUALITY_RULE)
        fallback = CategoryResolution(UNFILLED_WORKLOG_CODE, MappingSource.FALLBACK)
        # Только нужные поля и порциями: списаний сотни тысяч.
        worklogs = self.db.query(Worklog.id, Worklog.issue_id, Worklog.comment_text).yield_per(10_000)
        count = self._sync_mappings(
            "worklog",
            (
                (
                    worklog_id,
                    quality
                    if self.resolver.comment_too_short(comment)
                    else resolved.get(issue_id, fallback),
                )
                for worklog_id, issue_id, comment in worklogs
            ),
        )

        self.stats.worklogs_processed = count
        self.db.commit()
        logger.info(f"Worklog categories recalculated: {count}")
        return count

    def recalculate_for_issues(self, issue_ids: list[str]) -> int:
        """Пересчитать категории только для указанных issue_ids.

        Возвращает количество затронутых issues. Используется team-mode pipeline,
        чтобы не гонять полный recalculate_all для пары сотен задач.
        """
        if not issue_ids:
            return 0
        # Порциями: SQLite ограничивает число подстановок в запросе (32766),
        # а пересчёт после перечитывания задач с начала года приходит
        # с десятками тысяч идентификаторов.
        issues = []
        mapping_cache: dict = {}
        for start in range(0, len(issue_ids), _IN_CHUNK):
            chunk = issue_ids[start:start + _IN_CHUNK]
            issues.extend(self.db.query(Issue).filter(Issue.id.in_(chunk)).all())
            mapping_cache.update(
                ((m.entity_type, m.entity_id), m)
                for m in self.db.query(CategoryMapping).filter(
                    CategoryMapping.entity_type == "issue",
                    CategoryMapping.entity_id.in_(chunk),
                )
            )
        affected = 0
        backlog = BacklogService(self.db)
        closable = _closable_card_issue_ids(self.db)
        for issue in issues:
            resolution = self.resolver.resolve_for_issue(issue)
            category_changed = issue.category != resolution.category_code
            if category_changed:
                issue.category = resolution.category_code
                affected += 1
            # Тот же расширенный триггер sync_from_issue, что и в
            # recalculate_issues: при смене категории И для уже включённых
            # в реестр TRACKED-задач — чтобы Jira-поля доезжали до реестра.
            if (
                category_changed
                or resolution.category_code in TRACKED_CATEGORIES
                or (resolution.category_code in _ARCHIVE_CODES and issue.id in closable)
            ):
                backlog.sync_from_issue(issue, restore_project=category_changed)
            self._upsert_mapping(
                entity_type="issue",
                entity_id=issue.id,
                category=resolution.category_code,
                source_rule=resolution.source,
                cache=mapping_cache,
            )
        self.db.commit()
        subgroups = SubgroupResolver(self.db)
        for team in {i.team for i in issues if i.team}:
            subgroups.recompute_effective(team=team)
        return affected

    def recalculate_all(self) -> MappingStats:
        """Полный пересчёт: сначала задачи, затем worklog.

        Важно пересчитывать в этом порядке, т.к. worklog категория
        может зависеть от категории задачи.
        """
        logger.info("Starting full mapping recalculation...")
        self.stats = MappingStats()

        try:
            self.recalculate_issues()
            self.recalculate_worklogs()
            # Действующая группа задачи живёт по тем же правилам, что категория,
            # и обязана обновляться в том же проходе.
            SubgroupResolver(self.db).recompute_effective()
        finally:
            self.stats.finish()

        logger.info(f"Mapping recalculation complete in {self.stats.duration_seconds:.1f}s")
        return self.stats
