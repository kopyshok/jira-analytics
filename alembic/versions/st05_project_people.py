"""Источник назначений команды на момент утверждения проекта."""
import sqlalchemy as sa
from alembic import op

revision = "st05_project_people"
down_revision = "st04_team_planning"
branch_labels = depends_on = None


def upgrade():
    op.add_column("scenario_allocation_snapshots", sa.Column("project_people", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("scenario_allocation_snapshots") as batch:
        batch.drop_column("project_people")
