"""issues (resolution, resolved_at) — отчёт KPI по всем командам считался десятки секунд."""
from alembic import op

revision = "st13_kpi_issue_resolution_index"
down_revision = "st13_backlog_archived_manually"
branch_labels = depends_on = None


def upgrade() -> None:
    # Метрики KPI отбирают закрытые задачи по резолюции и дате закрытия.
    # Одиночный индекс по резолюции даёт лишь «все выполненные задачи
    # компании», а с датой — только задачи периода.
    op.create_index("ix_issues_resolution_resolved_at", "issues", ["resolution", "resolved_at"])


def downgrade() -> None:
    op.drop_index("ix_issues_resolution_resolved_at", table_name="issues")
