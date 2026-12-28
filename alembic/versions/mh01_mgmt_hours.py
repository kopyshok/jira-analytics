"""Часы управления на эпиках: категория списаний и стартовые настройки правила.

Категория нужна отчётам по людям: распределённые часы управления показываются
отдельной строкой, а не внутри проектной работы. Правило (с какой даты и по
какой фразе в комментарии) редактируется в настройках; здесь — только значения
на момент выпуска, и только если администратор их ещё не задавал.
"""
from datetime import datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "mh01_mgmt_hours"
down_revision = "st15_project_customer_from_jira"
branch_labels = depends_on = None

CATEGORY = "mgmt_redistributed"
SETTINGS = {
    "mgmt_hours_from": "2026-11-01",
    "mgmt_hours_comment": "распределение управленческих часов",
}

categories = sa.table(
    "categories", sa.column("id", sa.String), sa.column("code", sa.String),
    sa.column("label", sa.String), sa.column("color", sa.String),
    sa.column("work_type_id", sa.String), sa.column("sort_order", sa.Integer),
    sa.column("is_system", sa.Boolean), sa.column("created_at", sa.DateTime),
    sa.column("updated_at", sa.DateTime),
)
work_types = sa.table("mandatory_work_types", sa.column("id", sa.String), sa.column("code", sa.String))
settings = sa.table(
    "app_settings", sa.column("id", sa.String), sa.column("key", sa.String),
    sa.column("value", sa.Text), sa.column("created_at", sa.DateTime),
    sa.column("updated_at", sa.DateTime),
)


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.utcnow()
    if not bind.execute(sa.select(categories.c.id).where(categories.c.code == CATEGORY)).first():
        # Вид работ — «Руководство и администрирование», если он есть в справочнике.
        work_type = bind.execute(
            sa.select(work_types.c.id).where(work_types.c.code == "management_admin")
        ).scalar()
        bind.execute(categories.insert().values(
            id=str(uuid4()), code=CATEGORY, label="Управление (распределено)", color="#8E7CC3",
            work_type_id=work_type, sort_order=7, is_system=True, created_at=now, updated_at=now,
        ))
    for key, value in SETTINGS.items():
        if not bind.execute(sa.select(settings.c.id).where(settings.c.key == key)).first():
            bind.execute(settings.insert().values(
                id=str(uuid4()), key=key, value=value, created_at=now, updated_at=now,
            ))


def downgrade() -> None:
    op.execute(settings.delete().where(settings.c.key.in_(list(SETTINGS))))
    op.execute(categories.delete().where(categories.c.code == CATEGORY))
