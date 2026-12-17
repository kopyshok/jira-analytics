"""Заказчик проекта берётся из карточки проекта в Jira.

При переходе на «проекты целиком» в каждую команду и квартал скопировали
заказчика с эпика команды, и обновление из Jira до него больше не доходило.
Копии сбрасываем: без ручного выбора экран показывает заказчика из Jira.
Утверждённые снимки сценариев не меняются.
"""
import sqlalchemy as sa
from alembic import op

revision = "st15_project_customer_from_jira"
down_revision = "st14_research_work_type"
branch_labels = depends_on = None


def upgrade() -> None:
    quarters = sa.table("team_project_quarters", sa.column("customer", sa.Text))
    op.execute(quarters.update().values(customer=None))


def downgrade() -> None:
    # Сброшенные копии не восстанавливаются, старой версии подходит пустое значение.
    pass
