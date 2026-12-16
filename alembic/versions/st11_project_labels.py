"""Привести стандартные названия в справочнике к названиям проектных категорий."""
import sqlalchemy as sa
from alembic import op

revision = "st11_project_labels"
down_revision = "st10_quarter_results"
branch_labels = depends_on = None

_labels = (
    ("initiatives_rfa", "Инициативы и RFA", "Проекты"),
    ("archive_target", "Архив целевых задач", "Архив проектов и этапов"),
)


def _rename(code: str, old: str, new: str) -> None:
    categories = sa.table("categories", sa.column("code", sa.String), sa.column("label", sa.String))
    op.execute(
        categories.update()
        .where(categories.c.code == code, categories.c.label == old)
        .values(label=new)
    )


def upgrade() -> None:
    for code, old, new in _labels:
        _rename(code, old, new)


def downgrade() -> None:
    for code, old, new in _labels:
        _rename(code, new, old)
