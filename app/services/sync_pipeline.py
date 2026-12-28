"""PipelineOrchestrator — единая точка запуска стадий sync.

Стадии описаны как наследники Stage. Оркестратор:
- Запускает их по порядку для выбранного mode
- Перехватывает ошибки: critical → stop+failed, non-critical → warn+partial
- Публикует stage_start/stage_done/stage_failed/pipeline_done в EventBroadcaster
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Callable, Optional

from app.core import error_log
from app.core.loop_guard import run_blocking
from app.services.event_bus import EventBroadcaster

logger = logging.getLogger(__name__)

_STAGE_INVALIDATES_TO_ENTITY: dict[str, str] = {
    "issues": "issues",
    "tree": "issues",
    "backlog": "backlog",
    "planning": "planning",
    "worklogs": "worklogs",
    "capacity": "capacity",
    "analytics": "analytics",
    "projects": "projects",
    "production-calendar": "capacity",
    "employees": "employees",
}


class PipelineAborted(Exception):
    """Остановить конвейер перед следующей стадией; текст — причина для истории запусков."""


class Stage(ABC):
    name: str = ""
    critical: bool = True

    @abstractmethod
    async def run(self, ctx: dict) -> dict:
        """Выполнить стадию. Возвращает словарь counts для отчёта."""

    def invalidates(self) -> list[str]:
        return []


class PipelineOrchestrator:
    def __init__(
        self,
        stages: list[Stage],
        db,
        bus: EventBroadcaster,
        before_stage: Optional[Callable[[], None]] = None,
    ) -> None:
        self.stages = stages
        self.db = db
        self.bus = bus
        # Перед каждой стадией (например, продлить блокировку долгого прогона).
        # ``PipelineAborted`` из него останавливает конвейер, прочие сбои — нет.
        self.before_stage = before_stage

    async def run(
        self,
        *,
        mode: str,
        trigger: str,
        team: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        ctx: dict[str, Any] = {"mode": mode, "team": team, "run_id": run_id}
        stages_report: list[dict] = []
        had_non_critical_failure = False
        touched_entities: set[str] = set()

        await self.bus.publish({"type": "sync_started", "run_id": run_id, "mode": mode, "trigger": trigger})

        for stage in self.stages:
            if self.before_stage is not None:
                try:
                    self.before_stage()
                except PipelineAborted as exc:
                    logger.warning("Pipeline aborted before stage %s: %s", stage.name, exc)
                    await self.bus.publish({"type": "pipeline_done", "run_id": run_id, "status": "failed"})
                    return {"status": "failed", "stages": stages_report, "error": str(exc)}
                except Exception:
                    # Предыдущая стадия уже завершилась; откат лишь снимает сломанную
                    # транзакцию, чтобы следующая стадия могла работать с базой.
                    logger.exception("Pipeline before_stage hook failed before %s", stage.name)
                    try:
                        self.db.rollback()
                    except Exception:
                        logger.exception("Pipeline session rollback failed")
            started = datetime.utcnow()
            await self.bus.publish({"type": "stage_start", "stage": stage.name, "run_id": run_id})
            try:
                counts = await stage.run(ctx)
                finished = datetime.utcnow()
                # Длительность этапов — в журнал: по ней видно, какой этап держит синк.
                logger.info(
                    "Синхронизация %s: этап «%s» — %.1f с", run_id, stage.name, (finished - started).total_seconds(),
                )
                stages_report.append({
                    "stage": stage.name,
                    "started": started.isoformat(),
                    "finished": finished.isoformat(),
                    "status": "ok",
                    "counts": counts or {},
                })
                for key in stage.invalidates():
                    entity = _STAGE_INVALIDATES_TO_ENTITY.get(key)
                    if entity:
                        touched_entities.add(entity)
                await self.bus.publish({
                    "type": "stage_done",
                    "stage": stage.name,
                    "run_id": run_id,
                    "duration_ms": int((finished - started).total_seconds() * 1000),
                    "invalidates": stage.invalidates(),
                })
            except asyncio.CancelledError:
                stages_report.append({
                    "stage": stage.name,
                    "started": started.isoformat(),
                    "status": "cancelled",
                })
                await self.bus.publish({"type": "pipeline_done", "run_id": run_id, "status": "cancelled"})
                return {"status": "cancelled", "stages": stages_report}
            except Exception as exc:
                logger.exception("Pipeline stage %s failed", stage.name)
                error_log.record_background(f"Синхронизация, этап «{stage.name}»", exc)
                # Сломанная транзакция этапа: откатить сразу — иначе она держит
                # строки до конца запуска, а итог запуска не запишется.
                try:
                    self.db.rollback()
                except Exception:
                    logger.exception("Pipeline session rollback failed")
                stages_report.append({
                    "stage": stage.name,
                    "started": started.isoformat(),
                    "finished": datetime.utcnow().isoformat(),
                    "status": "failed",
                    "error": str(exc),
                })
                await self.bus.publish({
                    "type": "stage_failed",
                    "stage": stage.name,
                    "run_id": run_id,
                    "error": str(exc),
                    "critical": stage.critical,
                })
                if stage.critical:
                    await self.bus.publish({"type": "pipeline_done", "run_id": run_id, "status": "failed"})
                    return {"status": "failed", "stages": stages_report, "error": str(exc)}
                had_non_critical_failure = True

        status = "partial" if had_non_critical_failure else "ok"
        await self.bus.publish({"type": "pipeline_done", "run_id": run_id, "status": status})
        if touched_entities:
            await self.bus.publish({"type": "entity_changed", "entities": sorted(touched_entities)})
        return {"status": status, "stages": stages_report}


# === Stages ===

class CalendarStage(Stage):
    name = "calendar"
    critical = False  # non-critical: при отсутствии откатимся к hours_per_day=8

    def __init__(self, calendar_svc, year: Optional[int] = None) -> None:
        self.svc = calendar_svc
        self.year = year

    async def run(self, ctx: dict) -> dict:
        year = self.year or datetime.utcnow().year
        result = await self.svc.sync_year(year)
        inserted = getattr(result, "inserted", 0) if result is not None else 0
        return {"year": year, "days_inserted": inserted}

    def invalidates(self) -> list[str]:
        return ["production-calendar", "capacity"]


class ProjectsStage(Stage):
    name = "projects"
    critical = True

    def __init__(self, sync_svc) -> None:
        self.svc = sync_svc

    async def run(self, ctx: dict) -> dict:
        count = await self.svc.sync_projects()
        return {"count": count if isinstance(count, int) else 0}

    def invalidates(self) -> list[str]:
        return ["projects"]


class IssuesIncrementalStage(Stage):
    name = "issues"
    critical = True

    def __init__(self, sync_svc) -> None:
        self.svc = sync_svc

    async def run(self, ctx: dict) -> dict:
        result = await self.svc.sync_issues(incremental=True)
        # Передаём ключи upsert-нутых задач следующим стадиям (MappingStage),
        # чтобы пересчёт категорий захватил задачи с изменившимся parent_id,
        # даже если по ним не было новых ворклогов.
        touched = getattr(self.svc.stats, "touched_issue_keys", None)
        if isinstance(touched, (set, list, tuple)) and touched:
            existing = ctx.get("touched_issue_keys") or []
            merged = set(existing) | set(touched)
            ctx["touched_issue_keys"] = list(merged)
        return {"updated": result} if isinstance(result, int) else (result or {})

    def invalidates(self) -> list[str]:
        return ["issues", "tree", "backlog", "planning"]


class IssuesFullStage(Stage):
    name = "issues"
    critical = True

    def __init__(self, sync_svc) -> None:
        self.svc = sync_svc

    async def run(self, ctx: dict) -> dict:
        result = await self.svc.sync_issues(incremental=False)
        return {"updated": result} if isinstance(result, int) else (result or {})

    def invalidates(self) -> list[str]:
        return ["issues", "tree", "backlog", "planning"]


class PausedDaysStage(Stage):
    """Дни простоя задач в статусе паузы — вычитаются из факта Cycle Time."""

    name = "paused_days"
    critical = False  # non-critical: без неё Cycle Time считается как раньше

    def __init__(self, sync_svc, incremental: bool = True) -> None:
        self.svc = sync_svc
        self.incremental = incremental

    async def run(self, ctx: dict) -> dict:
        result = await self.svc.sync_paused_days(incremental=self.incremental)
        return {"updated": result if isinstance(result, int) else 0}

    def invalidates(self) -> list[str]:
        return ["issues"]


class StaleDeveloperFieldStage(Stage):
    """Поле «Разработчик» у переехавших задач: Jira его хранит, мы чистим."""

    name = "stale_fields"
    critical = False  # non-critical: без неё в срезах остаются мёртвые значения

    def __init__(self, sync_svc) -> None:
        self.svc = sync_svc

    async def run(self, ctx: dict) -> dict:
        result = await self.svc.clear_stale_developer_field()
        return result if isinstance(result, dict) else {}

    def invalidates(self) -> list[str]:
        return ["issues"]


class WorklogsDeltaStage(Stage):
    name = "worklogs"
    critical = True

    def __init__(self, sync_svc) -> None:
        self.svc = sync_svc

    async def run(self, ctx: dict) -> dict:
        from datetime import date, datetime, timedelta, timezone
        fallback_since = date.today() - timedelta(days=7)
        explicit_since = ctx.get("since")

        if explicit_since is not None:
            # Явное значение из PipelineRequest — использовать как есть
            if isinstance(explicit_since, str):
                since = date.fromisoformat(explicit_since)
            else:
                since = explicit_since
        else:
            # Читаем cursor из sync_state
            team_or_empty: str = ctx.get("team") or ""
            cursor_state = self.svc._get_sync_state("worklogs", scope=team_or_empty)
            if cursor_state is not None and cursor_state.last_success_at is not None:
                # Overlap 24h — покрывает back-dated ворклоги за тот же день
                cursor_dt = cursor_state.last_success_at
                if cursor_dt.tzinfo is None:
                    cursor_dt = cursor_dt.replace(tzinfo=timezone.utc)
                overlap_since = (cursor_dt - timedelta(hours=24)).date()
                since = max(overlap_since, fallback_since)
            else:
                since = fallback_since

        kwargs: dict = {"since": since}
        team_or_empty = ctx.get("team") or ""
        if ctx.get("team"):
            kwargs["teams"] = [ctx["team"]]

        # Фиксируем момент начала run — cursor пишется по этой точке,
        # чтобы следующий run не пропустил ворклоги, появившиеся в процессе.
        started_at = datetime.now(tz=timezone.utc)

        result = await self.svc.update_worklogs_v2(**kwargs)

        # Успешно завершились — обновить cursor (scope = team или "")
        self.svc._update_sync_state(
            "worklogs",
            last_success=started_at.replace(tzinfo=None),  # хранится UTC naive
            scope=team_or_empty,
        )

        # result — UpdateStats (dataclass) или dict (в моках)
        if isinstance(result, dict):
            upserted = result.get("worklogs_upserted", 0)
            issue_keys = list(result.get("issue_keys") or [])
        else:
            upserted = getattr(result, "worklogs_upserted", 0)
            issue_keys = list(getattr(result, "touched_issue_keys", None) or [])

        if issue_keys:
            existing = ctx.get("touched_issue_keys") or []
            ctx["touched_issue_keys"] = list(set(existing) | set(issue_keys))

        return {"worklogs_upserted": upserted, "issue_keys_count": len(issue_keys)}

    def invalidates(self) -> list[str]:
        return ["analytics", "capacity", "employees"]


class WorklogsFullStage(Stage):
    name = "worklogs"
    critical = True

    def __init__(self, sync_svc, since=None, started_from=None) -> None:
        self.svc = sync_svc
        self.since = since
        self.started_from = started_from

    async def run(self, ctx: dict) -> dict:
        from datetime import date, timedelta
        since = self.since or ctx.get("since")
        if since is None:
            since = date.today() - timedelta(days=90)
        elif isinstance(since, str):
            since = date.fromisoformat(since)

        result = await self.svc.update_worklogs_v2(since=since, started_from=self.started_from)
        if hasattr(result, "worklogs_upserted"):
            return {
                "worklogs_upserted": result.worklogs_upserted,
                "worklogs_deleted": result.worklogs_deleted,
                "issues_scanned": (
                    result.bucket_a_issues_scanned
                    + result.bucket_b_issues_scanned
                ),
            }
        return result or {}

    def invalidates(self) -> list[str]:
        return ["analytics", "capacity", "employees"]


class IssuesRefreshByKeysStage(Stage):
    name = "issues_refresh"
    critical = True

    def __init__(self, sync_svc) -> None:
        self.svc = sync_svc

    async def run(self, ctx: dict) -> dict:
        keys = ctx.get("touched_issue_keys") or []
        if not keys:
            return {"refreshed": 0}
        result = await self.svc.refresh_issues_by_keys(jira_keys=keys)
        # refresh_issues_by_keys returns Tuple[int, int] (matched, total)
        if isinstance(result, tuple):
            matched, total = result
            ctx["touched_issue_ids"] = []  # no ids returned in this variant
            return {"refreshed": matched, "total_requested": total}
        elif isinstance(result, dict):
            ctx["touched_issue_ids"] = result.get("issue_ids", [])
            return {"refreshed": result.get("refreshed", len(keys))}
        return {"refreshed": 0}

    def invalidates(self) -> list[str]:
        return ["issues", "tree"]


class MappingStage(Stage):
    name = "mapping"
    critical = False  # mapping recalc — non-critical

    def __init__(self, mapping_svc) -> None:
        self.svc = mapping_svc

    async def run(self, ctx: dict) -> dict:
        ids: list | None = ctx.get("touched_issue_ids")
        if not ids:
            keys: list | None = ctx.get("touched_issue_keys")
            if keys:
                from app.models.issue import Issue
                rows = self.svc.db.query(Issue.id).filter(Issue.key.in_(keys)).all()
                ids = [row[0] for row in rows]

        # Пересчёт по всем задачам — десятки секунд (копия прода, 144 тыс. задач: 15 с на SQLite).
        # В цикле обработки он остановил бы весь сервис — считаем в рабочем потоке.
        self.svc.db.commit()
        if ids:
            affected = await run_blocking(self.svc.recalculate_for_issues, ids)
        else:
            affected = await run_blocking(self.svc.recalculate_all)
        # recalculate_all returns MappingStats, recalculate_for_issues returns int
        if hasattr(affected, "issues_processed"):
            return {"affected": affected.issues_processed}
        return {"affected": affected}

    def invalidates(self) -> list[str]:
        return ["analytics"]


def build_pipeline(*, mode: str, services: dict, team: Optional[str] = None) -> list[Stage]:
    """Собрать список стадий по режиму. services: {sync, calendar, mapping}."""
    sync = services["sync"]
    calendar = services["calendar"]
    mapping = services["mapping"]

    if mode == "quick":
        return [WorklogsDeltaStage(sync)]
    if mode == "normal":
        return [
            CalendarStage(calendar),
            ProjectsStage(sync),
            IssuesIncrementalStage(sync),
            StaleDeveloperFieldStage(sync),
            PausedDaysStage(sync),
            WorklogsDeltaStage(sync),
            MappingStage(mapping),
        ]
    if mode == "full":
        return [
            CalendarStage(calendar),
            ProjectsStage(sync),
            IssuesFullStage(sync),
            StaleDeveloperFieldStage(sync),
            PausedDaysStage(sync, incremental=False),
            WorklogsFullStage(sync),
            MappingStage(mapping),
        ]
    if mode == "team":
        if not team:
            raise ValueError("team mode requires `team` argument")
        return [
            WorklogsDeltaStage(sync),
            IssuesRefreshByKeysStage(sync),
            MappingStage(mapping),
        ]
    raise ValueError(f"Unknown pipeline mode: {mode}")
