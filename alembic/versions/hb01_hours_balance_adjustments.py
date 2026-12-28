"""hours_balance_resets, hours_balance_paid_days — ручные правки баланса часов

Revision ID: hb01_hours_balance_adjustments
Revises: st15_project_customer_from_jira
Create Date: 2026-12-28

Сброс отклонений до даты (одна запись на сотрудника) и дни, переработка
которых оплачена. Удаление сотрудника убирает строки.

Самодостаточна: не импортирует код приложения. Локальная база получает
таблицы раньше миграции — от create_all в тестах; тогда пропускаем.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op

revision: str = "hb01_hours_balance_adjustments"
down_revision: Union[str, None] = "st15_project_customer_from_jira"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RESETS = "hours_balance_resets"
PAID_DAYS = "hours_balance_paid_days"


def _exists(table: str) -> bool:
    return not context.is_offline_mode() and sa.inspect(op.get_bind()).has_table(table)


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "employee_id", sa.String(36),
            sa.ForeignKey("employees.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("set_by_name", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    ]


def upgrade() -> None:
    if not _exists(RESETS):
        op.create_table(
            RESETS,
            *_common(),
            sa.Column("reset_date", sa.Date(), nullable=False),
            sa.UniqueConstraint("employee_id", name="uq_hours_balance_reset_employee"),
        )
    if not _exists(PAID_DAYS):
        op.create_table(
            PAID_DAYS,
            *_common(),
            sa.Column("day", sa.Date(), nullable=False),
            # Покрывает и выборку по сотруднику — отдельный индекс не нужен.
            sa.UniqueConstraint("employee_id", "day", name="uq_hours_balance_paid_day"),
        )


def downgrade() -> None:
    op.drop_table(PAID_DAYS)
    op.drop_table(RESETS)
