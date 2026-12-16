"""Слияние категорий при обновлении релиза."""
from pathlib import Path
from runpy import run_path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pydantic import ValidationError
from sqlalchemy import select

from app.api.endpoints.categories import CategoryCreate
from app.api.endpoints.issue_config import BatchCategoryRequest, SetCategoryRequest, VerifyRequest
from app.api.endpoints.scope import CategoryOverrideCreate, ScopeRootCreate
from app.models import Category, CategoryMapping, CategoryOverride, Issue, MandatoryWorkType, Project, ScopeRoot
from app.services.category_resolver import CategoryResolver

OLD = "quarterly_tasks"
TARGET = "initiatives_rfa"


def migrate(db):
    script = run_path(str(Path(__file__).parents[1] / "alembic/versions/st12_merge_project_categories.py"))
    with Operations.context(MigrationContext.configure(db.connection())):
        script["upgrade"]()
    db.expire_all()


def test_merge_keeps_manual_and_inherited_values_distinct(db_session):
    db = db_session
    db.add_all([
        Category(code=OLD, label="Квартальные задачи"),
        Category(code=TARGET, label="Мои проекты", color="#aabbcc"),
        Project(id="p", key="T", jira_project_id="jp", name="Test"),
        CategoryMapping(entity_id="work", entity_type="worklog", category=OLD),
        CategoryOverride(jira_issue_key="T-5", category_code=OLD),
        ScopeRoot(jira_issue_key="T-6", category_code=OLD),
    ])
    db.flush()
    for key, code, assigned in [("T-1", OLD, OLD), ("T-2", OLD, None), ("T-3", "archive", "archive")]:
        db.add(Issue(id=key, key=key, jira_issue_id=key, summary=key, project_id="p", status="Open",
                     issue_type="Task", parent_id=None if key == "T-1" else "T-1",
                     category=code, assigned_category=assigned, category_context=OLD,
                     category_verified=True, include_in_analysis=code != "archive"))
        db.flush()
    migrate(db)
    migrate(db)
    assert db.execute(select(Category.code, Category.label, Category.color)).all() == [
        (TARGET, "Мои проекты", "#aabbcc"),
    ]
    assert db.get(Issue, "T-1").assigned_category == TARGET
    child = db.get(Issue, "T-2")
    assert child.category == TARGET and child.assigned_category is None
    assert CategoryResolver(db).resolve_for_issue(child).category_code == TARGET
    archived = db.get(Issue, "T-3")
    assert archived.category == archived.assigned_category == "archive"
    assert archived.category_context == TARGET and archived.category_verified and not archived.include_in_analysis
    assert db.query(CategoryMapping.category).scalar() == TARGET
    assert db.query(CategoryOverride.category_code).scalar() == TARGET
    assert db.query(ScopeRoot.category_code).scalar() == TARGET


def test_missing_destination_reuses_previous_dictionary_entry(db_session):
    db_session.add(Category(id="source", code=OLD, label="Квартальные задачи", color="#aabbcc"))
    db_session.flush()
    migrate(db_session)
    assert db_session.execute(select(Category.id, Category.code, Category.label, Category.color)).one() == (
        "source", TARGET, "Проекты", "#aabbcc",
    )


@pytest.mark.parametrize("configured", [None, "current"])
def test_merge_keeps_project_work_type_or_inherits_previous_one(db_session, configured):
    db_session.add_all(MandatoryWorkType(id=key, code=key, label=key) for key in ("old", "current"))
    db_session.flush()
    db_session.add_all([
        Category(code=OLD, label="Квартальные задачи", work_type_id="old"),
        Category(code=TARGET, label="Проекты", work_type_id=configured),
    ])
    db_session.flush()
    migrate(db_session)
    assert db_session.query(Category.work_type_id).scalar() == (configured or "old")


def test_merge_failure_rolls_back_category_changes(db_session):
    db_session.add_all([
        Category(code=OLD, label="Прежняя"),
        Category(code=TARGET, label="Проекты"),
        CategoryMapping(entity_id="work", entity_type="worklog", category=OLD),
        ScopeRoot(jira_issue_key="T-1", category_code=OLD),
    ])
    db_session.commit()
    with pytest.raises(RuntimeError, match="Прервать"):
        with db_session.begin():
            migrate(db_session)
            assert db_session.query(CategoryMapping.category).scalar() == TARGET
            raise RuntimeError("Прервать перенос")
    assert db_session.query(CategoryMapping.category).scalar() == OLD
    assert db_session.query(ScopeRoot.category_code).scalar() == OLD
    assert set(db_session.scalars(select(Category.code))) == {OLD, TARGET}


@pytest.mark.parametrize("model,values", [
    (CategoryCreate, dict(label="Старая", code=OLD)),
    (SetCategoryRequest, dict(category_code=OLD)),
    (BatchCategoryRequest, dict(category_code=OLD, issue_ids=["i"])),
    (VerifyRequest, dict(category_code=OLD, has_category_code=True)),
    (ScopeRootCreate, dict(category_code=OLD, jira_issue_key="T-1")),
    (CategoryOverrideCreate, dict(category_code=OLD, jira_issue_key="T-1")),
])
def test_stale_client_cannot_restore_old_code(model, values):
    with pytest.raises(ValidationError, match="Проекты"):
        model(**values)
