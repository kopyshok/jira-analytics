"""Отнести категорию исследований к тому же виду работ, что и «Проекты».

Исследование внутри проекта теперь учитывается в проекте. Категория задач
и списания не меняются, только привязка категории к виду работ: её можно
вернуть в настройках категорий.
"""
import sqlalchemy as sa
from alembic import op

revision = "st14_research_work_type"
down_revision = "st13_kpi_issue_resolution_index"
branch_labels = depends_on = None

categories = sa.table("categories", sa.column("code", sa.String), sa.column("work_type_id", sa.String))


def upgrade() -> None:
    project_type = (
        sa.select(categories.c.work_type_id).where(categories.c.code == "initiatives_rfa").scalar_subquery()
    )
    op.execute(
        categories.update().where(categories.c.code == "research_discovery", project_type.is_not(None))
        .values(work_type_id=project_type)
    )


def downgrade() -> None:
    # Прежняя привязка не сохраняется, старой версии подходит и новая.
    pass
