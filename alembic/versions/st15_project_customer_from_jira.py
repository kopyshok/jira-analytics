"""Заказчик проекта берётся из карточки проекта в Jira.

При переходе на «проекты целиком» в каждую команду и квартал скопировали
заказчика с эпика команды, и обновление из Jira до него больше не доходило.
Копии сбрасываем там, где в карточке проекта заказчик есть: экран покажет его.
Где карточка пуста, значение команды остаётся — другого источника нет, его
снимет первая же смена заказчика в Jira. Утверждённые снимки сценариев не меняются.
"""
import sqlalchemy as sa
from alembic import op

revision = "st15_project_customer_from_jira"
down_revision = "st14_research_work_type"
branch_labels = depends_on = None


def upgrade() -> None:
    quarters = sa.table("team_project_quarters", sa.column("project_id", sa.String), sa.column("customer", sa.Text))
    cards = sa.table("backlog_items", sa.column("issue_id", sa.String), sa.column("customer", sa.Text),
                     sa.column("archived_at", sa.DateTime))
    known_in_jira = sa.exists().where(
        cards.c.issue_id == quarters.c.project_id, cards.c.archived_at.is_(None), cards.c.customer.is_not(None),
    )
    op.execute(quarters.update().where(known_in_jira).values(customer=None))


def downgrade() -> None:
    # Сброшенные копии не восстанавливаются, старой версии подходит пустое значение.
    pass
