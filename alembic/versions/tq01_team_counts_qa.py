"""Выключатель команды «Тестировщики в сценариях».

Выключен у всех: сводка ресурса сценария считает команду без тестировщиков,
пока администратор не включит их в реестре команд.
"""
import sqlalchemy as sa
from alembic import op

revision = "tq01_team_counts_qa"
down_revision = "hb01_hours_balance_adjustments"
branch_labels = depends_on = None


def upgrade() -> None:
    # В базе, собранной из моделей, колонка уже есть.
    if "counts_qa" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("teams")}:
        with op.batch_alter_table("teams") as batch:
            batch.add_column(
                sa.Column("counts_qa", sa.Boolean(), nullable=False, server_default=sa.false())
            )


def downgrade() -> None:
    with op.batch_alter_table("teams") as batch:
        batch.drop_column("counts_qa")
