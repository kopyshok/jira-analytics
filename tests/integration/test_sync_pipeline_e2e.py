"""Интеграционная проверка синхронизации на текущей схеме без обращений в Jira."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models import Issue, Project


@pytest.fixture
def e2e_db_session(testclient_db_session):
    """Отдельная база теста. Не трогаем работающий стенд браузерных проверок."""
    db = testclient_db_session
    db.add(Project(id="p", key="E2E", jira_project_id="jp", name="Test"))
    db.flush()
    db.add(Issue(key="E2E-1", jira_issue_id="j1", summary="Test", issue_type="Task",
                 project_id="p", status="Open", category="initiatives_rfa"))
    db.commit()
    return db


@pytest.mark.asyncio
async def test_pipeline_normal_mode_writes_sync_run(e2e_db_session):
    from app.repositories.sync_run import SyncRunRepository
    from app.services.event_bus import EventBroadcaster
    from app.services.mapping_service import MappingService
    from app.services.production_calendar_service import ProductionCalendarService
    from app.services.sync_pipeline import PipelineOrchestrator, build_pipeline
    from app.services.sync_service import SyncService

    # SyncService requires a JiraClient — use a mock
    mock_jira = MagicMock()
    fake_update_stats = MagicMock(worklogs_upserted=0)
    fake_update_stats.issue_keys = []
    fake_calendar_result = MagicMock(inserted=0)
    fake_mapping_stats = MagicMock(issues_processed=0)

    # Mock all network calls — we only test the orchestration logic
    with patch.object(SyncService, "sync_projects", AsyncMock(return_value=0)), \
         patch.object(SyncService, "sync_issues", AsyncMock(return_value=0)), \
         patch.object(SyncService, "update_worklogs_since", AsyncMock(return_value=fake_update_stats)), \
         patch.object(ProductionCalendarService, "sync_year", AsyncMock(return_value=fake_calendar_result)), \
         patch.object(MappingService, "recalculate_all", lambda self: fake_mapping_stats):

        services = {
            "sync": SyncService(e2e_db_session, mock_jira),
            "calendar": ProductionCalendarService(e2e_db_session),
            "mapping": MappingService(e2e_db_session),
        }
        stages = build_pipeline(mode="normal", services=services)
        bus = EventBroadcaster()
        repo = SyncRunRepository(e2e_db_session)
        run = repo.create(mode="normal", trigger="manual")
        orch = PipelineOrchestrator(stages, db=e2e_db_session, bus=bus)
        result = await orch.run(mode="normal", trigger="manual", run_id=run.id)
        repo.finalize(run.id, status=result["status"], stages=result["stages"])

    e2e_db_session.refresh(run)
    assert run.status == "ok", result
    # calendar + projects + issues + stale_fields + paused_days + worklogs + mapping
    assert len(run.stages_json) == 7
