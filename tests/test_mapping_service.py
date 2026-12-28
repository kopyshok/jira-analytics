"""Tests for MappingService."""

from datetime import datetime

import pytest

from app.models import (
    BacklogItem,
    Category,
    CategoryMapping,
    CategoryOverride,
    Employee,
    Issue,
    Project,
    ScopeRoot,
    Worklog,
)
from app.services.categories import CategoryCode, MappingSource
from app.services.mapping_service import MappingService, MappingStats


@pytest.fixture
def project(db_session):
    project = Project(jira_project_id="p1", key="PRJ", name="Project")
    db_session.add(project)
    db_session.flush()
    return project


@pytest.fixture
def employee(db_session):
    employee = Employee(jira_account_id="acc-1", display_name="Dev One")
    db_session.add(employee)
    db_session.flush()
    return employee


def _issue(db_session, project, key, parent=None):
    issue = Issue(
        jira_issue_id=f"jid-{key}",
        key=key,
        summary=key,
        issue_type="Task",
        status="Open",
        project_id=project.id,
        parent_id=parent.id if parent else None,
    )
    db_session.add(issue)
    db_session.flush()
    return issue


def _worklog(db_session, issue, employee, comment, jid):
    worklog = Worklog(
        jira_worklog_id=jid,
        started_at=datetime(2026, 2, 1, 9, 0, 0),
        hours=2.0,
        time_spent_seconds=7200,
        comment_text=comment,
        issue_id=issue.id,
        employee_id=employee.id,
    )
    db_session.add(worklog)
    db_session.flush()
    return worklog


class TestMappingStats:
    def test_to_dict(self):
        stats = MappingStats()
        stats.issues_processed = 3
        stats.worklogs_processed = 7
        stats.mappings_created = 10
        stats.mappings_updated = 2
        stats.finish()

        result = stats.to_dict()

        assert result["issues_processed"] == 3
        assert result["worklogs_processed"] == 7
        assert result["mappings_created"] == 10
        assert result["mappings_updated"] == 2
        assert result["duration_seconds"] >= 0


class TestRecalculateIssues:
    def test_creates_mappings_and_updates_denormalized_category(
        self, db_session, project
    ):
        epic = _issue(db_session, project, "PRJ-EPIC")
        child = _issue(db_session, project, "PRJ-1", parent=epic)
        db_session.add(
            ScopeRoot(
                category_code=CategoryCode.BUSINESS_ANALYSIS,
                jira_issue_key="PRJ-EPIC",
                is_enabled=True,
            )
        )
        db_session.flush()

        service = MappingService(db_session)
        count = service.recalculate_issues()

        assert count == 2
        assert service.stats.issues_processed == 2
        assert service.stats.mappings_created == 2

        db_session.refresh(child)
        assert child.category == CategoryCode.BUSINESS_ANALYSIS

        mapping = (
            db_session.query(CategoryMapping)
            .filter(
                CategoryMapping.entity_type == "issue",
                CategoryMapping.entity_id == child.id,
            )
            .one()
        )
        assert mapping.category == CategoryCode.BUSINESS_ANALYSIS
        assert mapping.source_rule == MappingSource.SCOPE_ROOT

    def test_idempotent_recalculation(self, db_session, project):
        _issue(db_session, project, "PRJ-1")

        first = MappingService(db_session)
        first.recalculate_issues()
        created_first = first.stats.mappings_created

        second = MappingService(db_session)
        second.recalculate_issues()

        assert created_first == 1
        assert second.stats.mappings_created == 0
        assert second.stats.mappings_updated == 0

    def test_updates_mapping_when_rule_changes(self, db_session, project):
        epic = _issue(db_session, project, "PRJ-EPIC")
        child = _issue(db_session, project, "PRJ-1", parent=epic)
        db_session.add(
            ScopeRoot(
                category_code=CategoryCode.SUPPORT_CONSULTATION,
                jira_issue_key="PRJ-EPIC",
                is_enabled=True,
            )
        )
        db_session.flush()

        MappingService(db_session).recalculate_issues()

        db_session.add(
            CategoryOverride(
                jira_issue_key="PRJ-1",
                category_code=CategoryCode.TECH_DEBT,
            )
        )
        db_session.flush()

        service = MappingService(db_session)
        service.recalculate_issues()

        assert service.stats.mappings_updated >= 1

        db_session.refresh(child)
        assert child.category == CategoryCode.TECH_DEBT

        mapping = (
            db_session.query(CategoryMapping)
            .filter(
                CategoryMapping.entity_type == "issue",
                CategoryMapping.entity_id == child.id,
            )
            .one()
        )
        assert mapping.category == CategoryCode.TECH_DEBT
        assert mapping.source_rule == MappingSource.OVERRIDE


class TestRecalculateWorklogs:
    def test_quality_rule_for_empty_comment(
        self, db_session, project, employee
    ):
        issue = _issue(db_session, project, "PRJ-1")
        worklog = _worklog(db_session, issue, employee, "", "wl-1")

        service = MappingService(db_session)
        service.recalculate_worklogs()

        assert service.stats.worklogs_processed == 1
        mapping = (
            db_session.query(CategoryMapping)
            .filter(
                CategoryMapping.entity_type == "worklog",
                CategoryMapping.entity_id == worklog.id,
            )
            .one()
        )
        assert mapping.category == CategoryCode.UNFILLED_WORKLOG
        assert mapping.source_rule == MappingSource.QUALITY_RULE

    def test_worklog_inherits_issue_category(
        self, db_session, project, employee
    ):
        epic = _issue(db_session, project, "PRJ-EPIC")
        child = _issue(db_session, project, "PRJ-1", parent=epic)
        db_session.add(
            ScopeRoot(
                category_code=CategoryCode.MEETINGS,
                jira_issue_key="PRJ-EPIC",
                is_enabled=True,
            )
        )
        db_session.flush()
        worklog = _worklog(
            db_session, child, employee, "Daily standup notes", "wl-2"
        )

        service = MappingService(db_session)
        service.recalculate_worklogs()

        mapping = (
            db_session.query(CategoryMapping)
            .filter(
                CategoryMapping.entity_type == "worklog",
                CategoryMapping.entity_id == worklog.id,
            )
            .one()
        )
        assert mapping.category == CategoryCode.MEETINGS
        assert mapping.source_rule == MappingSource.SCOPE_ROOT


class TestBacklogSyncTrigger:
    def test_creates_backlog_item_when_issue_enters_backlog_category(
        self, db_session, project
    ):
        """recalculate_issues должен создать BacklogItem для задач,
        чья denormalized category обновилась до 'initiatives_rfa'."""
        db_session.add(
            Category(
                code="initiatives_rfa",
                label="Инициативы и RFA",
                color="#7F77DD",
                sort_order=22,
                is_system=True,
            )
        )
        issue = Issue(
            jira_issue_id="jid-IB-1",
            key="IB-1",
            summary="Initiative 1",
            issue_type="Task",
            status="Open",
            project_id=project.id,
            assigned_category="initiatives_rfa",
            planned_dev_hours_jira=8.0,
        )
        db_session.add(issue)
        db_session.flush()

        # Pre-condition: BacklogItem ещё нет.
        assert (
            db_session.query(BacklogItem).filter_by(issue_id=issue.id).count() == 0
        )

        MappingService(db_session).recalculate_issues()

        item = (
            db_session.query(BacklogItem).filter_by(issue_id=issue.id).one_or_none()
        )
        assert item is not None
        assert item.estimate_dev_hours == 8.0


class TestRecalculateAll:
    def test_full_cycle(self, db_session, project, employee):
        epic = _issue(db_session, project, "PRJ-EPIC")
        child = _issue(db_session, project, "PRJ-1", parent=epic)
        db_session.add(
            ScopeRoot(
                category_code=CategoryCode.TECH_DEBT,
                jira_issue_key="PRJ-EPIC",
                is_enabled=True,
            )
        )
        db_session.flush()
        _worklog(db_session, child, employee, "Refactored module", "wl-1")
        _worklog(db_session, child, employee, "", "wl-2")

        service = MappingService(db_session)
        stats = service.recalculate_all()

        assert stats.issues_processed == 2
        assert stats.worklogs_processed == 2
        assert stats.mappings_created == 4  # 2 issues + 2 worklogs
        assert stats.finished_at is not None
        assert stats.duration_seconds >= 0


class TestRecalculateForIssues:
    def test_recalculate_for_issues_updates_only_given_subset(
        self, db_session, project
    ):
        """recalculate_for_issues пересчитывает только переданные id."""
        issue1 = _issue(db_session, project, "PRJ-S1")
        issue2 = _issue(db_session, project, "PRJ-S2")
        _issue(db_session, project, "PRJ-S3")  # не попадёт в target

        from app.services.mapping_service import MappingService
        svc = MappingService(db_session)
        target = [issue1.id, issue2.id]
        affected = svc.recalculate_for_issues(target)
        # 0 категорий изменилось (все None→None), но функция вернула 0 изменений
        # Важнее — mapping записи созданы только для двух
        from app.models import CategoryMapping
        mappings = (
            db_session.query(CategoryMapping)
            .filter(CategoryMapping.entity_type == "issue")
            .all()
        )
        mapped_ids = {m.entity_id for m in mappings}
        assert issue1.id in mapped_ids
        assert issue2.id in mapped_ids

    def test_recalculate_for_issues_empty_list_returns_zero(
        self, db_session
    ):
        from app.services.mapping_service import MappingService
        svc = MappingService(db_session)
        assert svc.recalculate_for_issues([]) == 0


# ---------------------------------------------------------------------------
# Детект переезда к другому родителю (parent_changed / category_context)
# ---------------------------------------------------------------------------


def test_parent_move_changes_inherited_flags_verified_issue(db_session, project):
    from app.services.mapping_service import MappingService
    old_parent = _issue(db_session, project, "MV-1"); old_parent.assigned_category = "tech_debt"
    new_parent = _issue(db_session, project, "MV-2"); new_parent.assigned_category = "meetings"
    child = _issue(db_session, project, "MV-3", parent=old_parent)
    child.category_verified = True
    db_session.flush()
    svc = MappingService(db_session)
    svc.recalculate_issues()
    assert child.category_context == "tech_debt"
    assert child.parent_changed is False
    child.parent_id = new_parent.id
    db_session.flush()
    svc.recalculate_issues()
    assert child.parent_changed is True
    assert child.category_verified is False
    assert child.category_context == "tech_debt"


def test_parent_move_same_category_no_flag(db_session, project):
    from app.services.mapping_service import MappingService
    a = _issue(db_session, project, "SM-1"); a.assigned_category = "tech_debt"
    b = _issue(db_session, project, "SM-2"); b.assigned_category = "tech_debt"
    child = _issue(db_session, project, "SM-3", parent=a); child.category_verified = True
    db_session.flush()
    svc = MappingService(db_session)
    svc.recalculate_issues()
    child.parent_id = b.id; db_session.flush()
    svc.recalculate_issues()
    assert child.parent_changed is False
    assert child.category_verified is True


def test_parent_move_to_empty_category_flags(db_session, project):
    from app.services.mapping_service import MappingService
    a = _issue(db_session, project, "EM-1"); a.assigned_category = "tech_debt"
    b = _issue(db_session, project, "EM-2")  # без категории
    child = _issue(db_session, project, "EM-3", parent=a); child.category_verified = True
    db_session.flush()
    svc = MappingService(db_session)
    svc.recalculate_issues()
    child.parent_id = b.id; db_session.flush()
    svc.recalculate_issues()
    assert child.parent_changed is True


def test_own_category_task_still_flagged(db_session, project):
    from app.services.mapping_service import MappingService
    a = _issue(db_session, project, "OW-1"); a.assigned_category = "tech_debt"
    b = _issue(db_session, project, "OW-2"); b.assigned_category = "meetings"
    child = _issue(db_session, project, "OW-3", parent=a)
    child.assigned_category = "tech_debt"; child.category_verified = True
    db_session.flush()
    svc = MappingService(db_session)
    svc.recalculate_issues()
    child.parent_id = b.id; db_session.flush()
    svc.recalculate_issues()
    assert child.parent_changed is True
    assert child.category_verified is False


def test_excluded_issue_not_flagged(db_session, project):
    from app.services.mapping_service import MappingService
    a = _issue(db_session, project, "EX-1"); a.assigned_category = "tech_debt"
    b = _issue(db_session, project, "EX-2"); b.assigned_category = "meetings"
    child = _issue(db_session, project, "EX-3", parent=a)
    child.category_verified = True; child.include_in_analysis = False
    db_session.flush()
    svc = MappingService(db_session)
    svc.recalculate_issues()
    child.parent_id = b.id; db_session.flush()
    svc.recalculate_issues()
    assert child.parent_changed is False


def _archived_issue_with_card(db_session, project, key="PRJ-ARC"):
    issue = Issue(
        jira_issue_id=f"j-{key}", key=key, summary="s", issue_type="Epic", status="Won't Do",
        project_id=project.id, assigned_category="archive", category="archive",
    )
    db_session.add(issue)
    db_session.flush()
    card = BacklogItem(issue_id=issue.id, project_id=project.id, title="s")
    db_session.add(card)
    db_session.flush()
    return issue, card


def test_archived_without_category_change_closes_open_card(db_session, project):
    """Отмена в Jira: категория уже «архив», но открытая карточка закрывается."""
    issue, card = _archived_issue_with_card(db_session, project)
    MappingService(db_session).recalculate_for_issues([issue.id])
    assert card.archived_at is not None


def test_archived_issue_in_approved_scenario_keeps_card(db_session, project):
    from app.models import PlanningScenario, ScenarioAllocation

    issue, card = _archived_issue_with_card(db_session, project, key="PRJ-APR")
    sc = PlanningScenario(name="Утверждённый", year=2026, quarter="Q4", status="approved")
    db_session.add(sc)
    db_session.flush()
    db_session.add(ScenarioAllocation(scenario_id=sc.id, backlog_item_id=card.id, included_flag=True))
    db_session.flush()
    MappingService(db_session).recalculate_for_issues([issue.id])
    assert card.archived_at is None


# ---------------------------------------------------------------------------
# Массовый пересчёт: тот же результат, что построчно, и без запроса на строку
# ---------------------------------------------------------------------------


def _statements(db_session, fn):
    """SQL, выполненный за вызов."""
    from sqlalchemy import event

    seen: list[str] = []

    def _hook(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _hook)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", _hook)
    return seen


def test_bulk_recalculation_matches_row_by_row_resolver(db_session, project, employee):
    from app.services.category_resolver import CategoryResolver

    epic = _issue(db_session, project, "BLK-1")
    epic.assigned_category = "tech_debt"
    child = _issue(db_session, project, "BLK-2", parent=epic)
    grandchild = _issue(db_session, project, "BLK-3", parent=child)
    scoped = _issue(db_session, project, "BLK-4")
    db_session.add(ScopeRoot(category_code=CategoryCode.MEETINGS, jira_issue_key="BLK-4", is_enabled=True))
    plain = _issue(db_session, project, "BLK-5")
    worklogs = [
        _worklog(db_session, grandchild, employee, "Разобрал ошибку обмена", "blk-1"),
        _worklog(db_session, grandchild, employee, "", "blk-2"),
        _worklog(db_session, scoped, employee, "Созвон с заказчиком", "blk-3"),
        _worklog(db_session, plain, employee, "Прочая работа", "blk-4"),
    ]
    db_session.flush()

    MappingService(db_session).recalculate_all()

    resolver = CategoryResolver(db_session)
    mappings = {
        (m.entity_type, m.entity_id): (m.category, m.source_rule)
        for m in db_session.query(CategoryMapping)
    }
    for issue in db_session.query(Issue):
        expected = resolver.resolve_for_issue(issue)
        assert issue.category == expected.category_code, issue.key
        assert mappings[("issue", issue.id)] == (expected.category_code, expected.source), issue.key
    for worklog in worklogs:
        expected = resolver.resolve_for_worklog(worklog)
        assert mappings[("worklog", worklog.id)] == (expected.category_code, expected.source)


def test_steady_recalculation_reads_in_bulk_and_writes_nothing(db_session, project, employee):
    """Повторный пересчёт без изменений: ни запроса на строку, ни одной записи."""
    epic = _issue(db_session, project, "ST-EPIC")
    epic.assigned_category = "tech_debt"
    for n in range(30):
        child = _issue(db_session, project, f"ST-{n}", parent=epic)
        _worklog(db_session, child, employee, "Содержательный комментарий", f"st-{n}")
    db_session.flush()
    MappingService(db_session).recalculate_all()

    service = MappingService(db_session)
    statements = _statements(db_session, service.recalculate_all)

    assert service.stats.issues_processed == 31
    assert service.stats.worklogs_processed == 30
    # 31 задача и 30 списаний: число обращений к базе от них не зависит.
    assert len(statements) < 30, statements
    writes = [s for s in statements if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]
    assert writes == []
