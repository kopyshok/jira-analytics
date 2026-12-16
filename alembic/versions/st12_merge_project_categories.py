"""Объединить квартальные задачи с проектами, не меняя состав планов."""
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "st12_merge_project_categories"
down_revision = "st11_project_labels"
branch_labels = depends_on = None

OLD = "quarterly_tasks"
PROJECT = "initiatives_rfa"

categories = sa.table(
    "categories", sa.column("id", sa.String), sa.column("code", sa.String),
    sa.column("label", sa.String), sa.column("color", sa.String),
    sa.column("work_type_id", sa.String), sa.column("sort_order", sa.Integer),
    sa.column("is_system", sa.Boolean), sa.column("created_at", sa.DateTime),
    sa.column("updated_at", sa.DateTime),
)


def upgrade() -> None:
    # Если администратор удалил «Проекты», сохраняем привязку старой категории.
    code = categories.c.code
    op.execute(
        categories.update().where(code == OLD, ~sa.exists().where(code == PROJECT))
        .values(code=PROJECT, label="Проекты")
    )
    # Переносим привязку только в пустое поле, иначе действует выбор для «Проектов».
    previous_type = sa.select(categories.c.work_type_id).where(code == OLD).scalar_subquery()
    op.execute(
        categories.update().where(code == PROJECT, categories.c.work_type_id.is_(None),
                                  previous_type.is_not(None))
        .values(work_type_id=previous_type)
    )
    # Обновляем только сам код. Унаследованные категории не становятся ручными.
    # category_context нужен для проверки смены родителя при следующем импорте.
    for name, field in (
        ("issues", "category"),
        ("issues", "assigned_category"),
        ("issues", "category_context"),
        ("category_mappings", "category"),
        ("scope_roots", "category_code"),
        ("category_overrides", "category_code"),
    ):
        table = sa.table(name, sa.column(field, sa.String))
        op.execute(table.update().where(table.c[field] == OLD).values({field: PROJECT}))
    op.execute(categories.delete().where(code == OLD))


def downgrade() -> None:
    """Вернуть справочник для старого сервиса. Исходные назначения восстановимы только из копии."""
    op.execute(categories.insert().from_select(
        ["id", "code", "label", "color", "work_type_id", "sort_order", "is_system", "created_at", "updated_at"],
        sa.select(
            sa.literal(str(uuid4())), sa.literal(OLD), sa.literal("Квартальные задачи"),
            sa.literal("#1D9E75"), categories.c.work_type_id, sa.literal(2),
            sa.false(), sa.func.now(), sa.func.now(),
        ).where(categories.c.code == PROJECT),
    ))
