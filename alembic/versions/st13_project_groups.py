"""Явный выбор групп проекта одной командой на квартал."""
import sqlalchemy as sa
from alembic import op

revision = "st13_project_groups"
down_revision = "st12_merge_project_categories"
branch_labels = depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("team_project_quarters") as batch:
        batch.add_column(sa.Column("subgroup_ids", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("team_project_quarters") as batch:
        batch.drop_column("subgroup_ids")
