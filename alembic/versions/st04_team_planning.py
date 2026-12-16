"""Подбор проектов для каждой команды и ручной выбор заказчика этапа."""
import sqlalchemy as sa
from alembic import op

revision = "st04_team_planning"
down_revision = "st03_team_estimates"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "team_project_planning",
        sa.Column("team", sa.String(200), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("included", sa.Boolean(), nullable=False),
    )
    op.add_column("backlog_items", sa.Column("customer_manual", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table("backlog_items") as batch:
        batch.drop_column("customer_manual")
    op.drop_table("team_project_planning")
