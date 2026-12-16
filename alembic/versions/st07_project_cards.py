"""Восстановить карточки открытых инициатив, представленных только этапами."""
import json
from datetime import datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "st07_project_cards"
down_revision = "st06_project_priority"
branch_labels = depends_on = None


def upgrade():
    db = op.get_bind()
    meta = sa.MetaData()
    issues = sa.Table("issues", meta, autoload_with=db)
    items = sa.Table("backlog_items", meta, autoload_with=db)
    stage, parent, item = issues.alias("stage"), issues.alias("parent"), items.alias("item")
    query = (sa.select(parent.c.id, parent.c.summary, parent.c.project_id, parent.c.team,
                       parent.c.participating_teams, stage.c.team.label("stage_team"), parent.c.cost_type,
                       parent.c.impact, parent.c.risk)
             .select_from(parent.join(stage, stage.c.parent_id == parent.c.id)
                          .join(item, item.c.issue_id == stage.c.id)
                          .outerjoin(items, items.c.issue_id == parent.c.id))
             .where(items.c.id.is_(None), item.c.archived_at.is_(None), stage.c.category == "initiatives_rfa",
                    stage.c.issue_type.in_(("Эпик", "Epic")), stage.c.team.isnot(None),
                    sa.or_(parent.c.issue_type.like("Инициатива%"), parent.c.issue_type.like("Initiative%")),
                    parent.c.assigned_category.is_(None),
                    sa.func.coalesce(parent.c.category, "").in_(("", "unfilled_worklog"))))
    for node in (parent, stage):
        query = query.where(sa.func.coalesce(node.c.status_category, "") != "done",
                            sa.func.coalesce(node.c.status, "").notin_((
                                "Отменено", "Отменена", "Отменён", "Отклонено", "Отклонена", "Cancelled",
                                "Canceled", "Rejected", "Won't Do", "Won't Fix")))
    cards = {}
    now = datetime.utcnow()
    for row in db.execute(query):
        if row.stage_team != row.team:
            try:
                teams = json.loads(row.participating_teams or "[]")
            except ValueError:
                continue
            if not isinstance(teams, list) or row.stage_team not in teams:
                continue
        cards[row.id] = dict(id=str(uuid4()), issue_id=row.id, project_id=row.project_id,
                             title=row.summary, cost_type=row.cost_type, impact=row.impact, risk=row.risk,
                             optimistic_multiplier=0.7, pessimistic_multiplier=1.5, created_at=now, updated_at=now)
    if cards:
        db.execute(items.insert(), list(cards.values()))


def downgrade():
    # Созданные карточки могут уже иметь оценки и назначения.
    pass
