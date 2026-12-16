"""Этапы Discovery и Delivery по командам."""
import sqlalchemy as sa
from alembic import op

revision = "st01_project_stages"
down_revision = "jr01_jira_dc_value_fixes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table("project_stages"):
        return
    op.create_table(
        "project_stages",
        sa.Column("issue_id", sa.String(36), sa.ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("team", sa.String(200), nullable=False, index=True),
        sa.Column("parent_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("peer_id", sa.String(36), sa.ForeignKey("issues.id", ondelete="SET NULL"), unique=True),
        sa.Column("expected", sa.String(7)),
        sa.Column("standalone", sa.Boolean(), nullable=False),
        sa.Column("version", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("project_stages")
