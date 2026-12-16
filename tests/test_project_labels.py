"""Обновление старых названий не меняет коды, цвета и пользовательские подписи."""
from pathlib import Path
from runpy import run_path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.models import Category


def test_project_labels_only_replace_old_defaults(db_session):
    rows = {
        "initiatives_rfa": "Инициативы и RFA",
        "archive_target": "Архив целевых задач",
        "quarterly_tasks": "Квартальные задачи",
        "custom": "Инициативы и RFA",
    }
    db_session.add_all(Category(code=code, label=label, color="#112233") for code, label in rows.items())
    db_session.flush()
    migration = run_path(str(Path(__file__).parents[1] / "alembic/versions/st11_project_labels.py"))
    with Operations.context(MigrationContext.configure(db_session.connection())):
        migration["upgrade"]()
        renamed = dict(db_session.execute(select(Category.code, Category.label)).all())
        assert renamed == {**rows, "initiatives_rfa": "Проекты", "archive_target": "Архив проектов и этапов"}
        db_session.query(Category).filter_by(code="initiatives_rfa").update({"label": "Программы"})
        migration["upgrade"]()
        assert dict(db_session.execute(select(Category.code, Category.label)).all()) == {
            **renamed, "initiatives_rfa": "Программы",
        }
        assert set(db_session.scalars(select(Category.color))) == {"#112233"}
        migration["downgrade"]()
        assert dict(db_session.execute(select(Category.code, Category.label)).all()) == {
            **rows, "initiatives_rfa": "Программы",
        }
