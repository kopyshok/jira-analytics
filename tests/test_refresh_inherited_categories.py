"""Разовая доработка: категория инициативы доходит до вложенных задач."""
from app.jobs.refresh_inherited_categories import FLAG_KEY, refresh_inherited_categories_once
from app.models.app_setting import AppSetting
from app.models.issue import Issue
from app.models.project import Project
from app.services.mapping_service import MappingService


def _issue(db, key, category, parent=None, assigned=None, **extra):
    db.add(Issue(id=key, jira_issue_id=key, key=key, summary=key, issue_type="Задача", status="В работе",
                 project_id="p1", parent_id=parent, category=category, assigned_category=assigned, **extra))


def _tree(db):
    db.add(Project(id="p1", jira_project_id="1", key="OS", name="OS"))
    _issue(db, "R", "initiatives_rfa", assigned="initiatives_rfa")
    _issue(db, "E", "unfilled_worklog", parent="R", category_context="unfilled_worklog", category_verified=True)
    _issue(db, "T", None, parent="E")
    # Уже отнесена к другой категории: прошлые отчёты не сдвигаем.
    _issue(db, "OLD", "support_consultation", parent="R")
    _issue(db, "ALONE", "unfilled_worklog")
    db.commit()


def test_fills_branch_once_and_keeps_history(db_session):
    _tree(db_session)
    factory = lambda: db_session  # noqa: E731 — сессия теста вместо своей

    assert refresh_inherited_categories_once(factory) == 2
    got = {i.id: i.category for i in db_session.query(Issue)}
    assert got == {"R": "initiatives_rfa", "E": "initiatives_rfa", "T": "initiatives_rfa",
                   "OLD": "support_consultation", "ALONE": "unfilled_worklog"}
    epic = db_session.get(Issue, "E")
    assert epic.category_verified and not epic.parent_changed
    assert db_session.query(AppSetting).filter_by(key=FLAG_KEY).count() == 1

    # Второй запуск сервиса ничего не трогает.
    epic.category = "unfilled_worklog"
    db_session.commit()
    assert refresh_inherited_categories_once(factory) == 0
    assert db_session.get(Issue, "E").category == "unfilled_worklog"


def test_interrupted_run_is_repeated(db_session, monkeypatch):
    _tree(db_session)
    factory = lambda: db_session  # noqa: E731
    with monkeypatch.context() as patch:
        patch.setattr(MappingService, "recalculate_for_issues", lambda *a: 1 / 0)
        assert refresh_inherited_categories_once(factory) == 0
    assert db_session.query(AppSetting).filter_by(key=FLAG_KEY).count() == 0
    assert refresh_inherited_categories_once(factory) == 2
