"""Заказчик из карточки Jira хранится у задачи и приходит любой синхронизацией.

Раньше его читала только кнопка «Обновить с Jira» в целевых задачах и писала
сразу в строку бэклога. Начальное значение берём из строк, где заказчика не
выбирали вручную: иначе первая синхронизация сочла бы каждого заказчика
сменившимся в Jira и сняла ручной выбор команд.
"""
import sqlalchemy as sa
from alembic import op

revision = "st16_issue_customer"
down_revision = "st15_project_customer_from_jira"
branch_labels = depends_on = None


def upgrade() -> None:
    # В базе, собранной из моделей, колонка уже есть.
    if "customer_display_name" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("issues")}:
        with op.batch_alter_table("issues") as batch:
            batch.add_column(sa.Column("customer_display_name", sa.Text(), nullable=True))

    issues = sa.table("issues", sa.column("id", sa.String), sa.column("customer_display_name", sa.Text))
    cards = sa.table("backlog_items", sa.column("issue_id", sa.String), sa.column("customer", sa.Text),
                     sa.column("customer_manual", sa.Boolean))
    from_jira = sa.and_(cards.c.customer.is_not(None), cards.c.customer_manual.is_(sa.false()))
    op.execute(
        issues.update()
        .where(issues.c.customer_display_name.is_(None),
               issues.c.id.in_(sa.select(cards.c.issue_id).where(from_jira)))
        .values(customer_display_name=sa.select(sa.func.max(cards.c.customer))
                .where(cards.c.issue_id == issues.c.id, from_jira).scalar_subquery())
    )


def downgrade() -> None:
    with op.batch_alter_table("issues") as batch:
        batch.drop_column("customer_display_name")
