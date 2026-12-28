"""issues: финансовые поля карточки проекта из Jira

Revision ID: fn01_issue_finance_fields
Revises: hb01_hours_balance_adjustments
Create Date: 2026-12-28

Стоимость анализа и разработки, экономический эффект, экономия, ожидаемый
эффект, срок окупаемости. Значения приходят синхронизацией по полям Jira,
выбранным в настройках.

Самодостаточна: не импортирует код приложения. В базе, собранной из моделей,
колонки уже есть — добавляем только недостающие.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "fn01_issue_finance_fields"
down_revision: Union[str, None] = "hb01_hours_balance_adjustments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    "finance_analysis_cost", "finance_dev_cost", "finance_effect_year",
    "finance_saving_year", "finance_expected_effect", "finance_payback_years",
)


def _existing() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("issues")}


def upgrade() -> None:
    missing = [name for name in COLUMNS if name not in _existing()]
    if missing:
        with op.batch_alter_table("issues") as batch:
            for name in missing:
                batch.add_column(sa.Column(name, sa.Float(), nullable=True))


def downgrade() -> None:
    present = [name for name in COLUMNS if name in _existing()]
    if present:
        with op.batch_alter_table("issues") as batch:
            for name in present:
                batch.drop_column(name)
