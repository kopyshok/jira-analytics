"""Перенести видимый приоритет проекта и сохранить выбор этапа с участниками."""
import json
from collections import defaultdict

import sqlalchemy as sa
from alembic import op

revision = "st06_project_priority"
down_revision = "st05_project_people"
branch_labels = depends_on = None


def upgrade():
    settings = op.create_table(
        "team_project_settings",
        sa.Column("team", sa.String(200), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("priority", sa.Integer()),
        sa.Column("people_issue_id", sa.String(36), sa.ForeignKey("issues.id", ondelete="SET NULL")),
    )
    issue = sa.table("issues", *(sa.column(name) for name in (
        "id", "key", "parent_id", "team", "issue_type", "participating_teams",
        "category", "status", "status_category", "manual_stage", "auto_stage")))
    parent = issue.alias("parent")
    item = sa.table("backlog_items", sa.column("issue_id"), sa.column("archived_at"), sa.column("priority"))
    stage = sa.table("project_stages", *(sa.column(name) for name in ("issue_id", "team", "parent_id", "kind")))
    rows = (sa.select(issue.c.id, issue.c.key, issue.c.team, issue.c.parent_id, issue.c.status_category,
                      issue.c.manual_stage, issue.c.auto_stage, stage.c.kind, item.c.priority,
                      parent.c.team.label("owner"), parent.c.participating_teams, parent.c.issue_type)
            .select_from(issue.join(parent, parent.c.id == issue.c.parent_id)
                         .join(item, item.c.issue_id == issue.c.id)
                         .outerjoin(stage, sa.and_(stage.c.issue_id == issue.c.id, stage.c.team == issue.c.team,
                                                   stage.c.parent_id == issue.c.parent_id)))
            .where(issue.c.issue_type.in_(("Эпик", "Epic")), issue.c.team.isnot(None), item.c.archived_at.is_(None),
                   sa.func.coalesce(issue.c.category, "").notin_(("archive", "archive_target")),
                   sa.func.coalesce(issue.c.status, "").notin_((
                       "Отменено", "Отменена", "Отменён", "Отклонено", "Отклонена", "Cancelled",
                       "Canceled", "Rejected", "Won't Do", "Won't Fix"))))
    groups = defaultdict(list)
    for row in op.get_bind().execute(rows):
        if not (row.issue_type or "").lower().startswith(("инициатива", "initiative")):
            continue
        if row.team != row.owner:
            try:
                teams = json.loads(row.participating_teams or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(teams, list) or row.team not in teams:
                continue
        groups[row.team, row.parent_id].append(row)

    values = []
    for (team, pid), group in groups.items():
        rank = min((r.priority for r in group if r.priority is not None), default=None)
        if rank is None:
            continue
        # До перехода при равных виде и статусе источник определялся приоритетом этапа.
        def order(r):
            kind = r.kind or r.manual_stage or r.auto_stage
            return (kind != "delivery", r.status_category == "done", r.priority is None, r.priority, r.key)

        old = min(group, key=order)
        first = min(group, key=lambda r: (*order(r)[:2], r.key))
        values.append(dict(team=team, project_id=pid, priority=rank,
                           people_issue_id=old.id if old.id != first.id else None))
    if values:
        op.bulk_insert(settings, values)


def downgrade():
    op.drop_table("team_project_settings")
