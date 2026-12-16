"""Оценки проектов команд."""
import sqlalchemy as sa
from alembic import op
revision = "st03_team_estimates"
down_revision = "st02_stage_rules"
branch_labels = depends_on = None

def upgrade():
    op.create_table("team_project_estimates",
        sa.Column("id",sa.String(36),primary_key=True),
        sa.Column("project_id",sa.String(36),sa.ForeignKey("issues.id"),nullable=False),
        sa.Column("team",sa.String(200),nullable=False),
        sa.Column("year",sa.Integer(),nullable=False),
        sa.Column("quarter",sa.Integer(),nullable=False),
        sa.Column("scope",sa.String(50),nullable=False),
        sa.Column("version",sa.String(36),nullable=False),
        sa.Column("hours",sa.JSON(),nullable=False),
        sa.Column("created_at",sa.DateTime(),nullable=False),
        sa.Column("updated_at",sa.DateTime(),nullable=False),
        sa.UniqueConstraint("team","year","quarter","project_id","scope"))

def downgrade():
    op.drop_table("team_project_estimates")
