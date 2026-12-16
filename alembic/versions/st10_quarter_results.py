"""Обязательства по проектам и их копия на дату утверждения."""
import sqlalchemy as sa
from alembic import op

revision = "st10_quarter_results"
down_revision = "st09_project_quarters"
branch_labels = depends_on = None

TABLES = ("scenario_allocations", "scenario_allocation_snapshots")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("quarter_result", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("quarter_result")
