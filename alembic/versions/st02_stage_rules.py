"""Определение этапов при загрузке и проверка вручную."""
from alembic import op
import sqlalchemy as sa
revision = "st02_stage_rules"
down_revision = "st01_project_stages"
branch_labels = depends_on = None

def upgrade():
    for name in ("auto_stage","manual_stage"):
        op.add_column("issues", sa.Column(name, sa.String(16), nullable=True))
    op.add_column("teams", sa.Column("stage_rules", sa.Text(), nullable=True))

def downgrade():
    op.drop_column("teams","stage_rules")
    for name in ("manual_stage","auto_stage"):
        op.drop_column("issues",name)
