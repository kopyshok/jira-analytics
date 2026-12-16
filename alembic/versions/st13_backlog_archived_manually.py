"""backlog_items.archived_manually — ручной архив не снимается синхронизацией."""
import sqlalchemy as sa
from alembic import op

revision = "st13_backlog_archived_manually"
down_revision = "st12_merge_project_categories"
branch_labels = depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("backlog_items") as batch:
        batch.add_column(sa.Column(
            "archived_manually", sa.Boolean(), nullable=False, server_default=sa.false(),
        ))


def downgrade() -> None:
    with op.batch_alter_table("backlog_items") as batch:
        batch.drop_column("archived_manually")
