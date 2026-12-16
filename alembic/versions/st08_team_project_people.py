"""Перенести видимые назначения с этапов в проект своей команды без изменения истории."""
from collections import defaultdict
import json

import sqlalchemy as sa
from alembic import op

revision = "st08_team_project_people"
down_revision = "st07_project_cards"
branch_labels = depends_on = None


def upgrade():
    people = op.create_table(
        "team_project_people",
        sa.Column("team", sa.String(200), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("assignee_employee_id", sa.String(36), sa.ForeignKey("employees.id", ondelete="SET NULL")),
        sa.Column("developer_employee_id", sa.String(36), sa.ForeignKey("employees.id", ondelete="SET NULL")),
        sa.Column("assignee_name", sa.String(255)),
        sa.Column("assignee_manual", sa.Boolean(), nullable=False),
        sa.Column("customer", sa.Text()),
    )
    db = op.get_bind()
    meta = sa.MetaData()
    issue = sa.Table("issues", meta, autoload_with=db)
    item = sa.Table("backlog_items", meta, autoload_with=db)
    stage = sa.Table("project_stages", meta, autoload_with=db)
    settings = sa.Table("team_project_settings", meta, autoload_with=db)
    allocation = sa.Table("scenario_allocations", meta, autoload_with=db)
    scenario = sa.Table("planning_scenarios", meta, autoload_with=db)
    parent = issue.alias("parent")
    card = item.alias("card")
    # У восстановленной карточки прежние назначения могли храниться на единственном
    # выбранном этапе, отличном от первого Delivery в общем списке.
    selected = defaultdict(set)
    picked = (sa.select(issue.c.team, issue.c.parent_id, issue.c.id)
              .select_from(allocation.join(scenario, scenario.c.id == allocation.c.scenario_id)
                           .join(item, item.c.id == allocation.c.backlog_item_id)
                           .join(issue, issue.c.id == item.c.issue_id)
                           .join(parent, parent.c.id == issue.c.parent_id))
              .where(scenario.c.status == "draft", allocation.c.included_flag.is_(True),
                     issue.c.team == scenario.c.team, issue.c.issue_type.in_(("Эпик", "Epic")),
                     parent.c.assigned_category.is_(None),
                     sa.func.coalesce(parent.c.category, "").in_(("", "unfilled_worklog"))))
    for team, pid, iid in db.execute(picked):
        selected[team, pid].add(iid)
    query = (sa.select(issue.c.id, issue.c.key, issue.c.team, issue.c.parent_id, issue.c.status_category,
                       issue.c.assignee_display_name, issue.c.manual_stage, issue.c.auto_stage, stage.c.kind,
                       settings.c.people_issue_id, parent.c.team.label("owner"), parent.c.participating_teams,
                       item.c.assignee_employee_id, item.c.developer_employee_id, item.c.assignee_manual,
                       item.c.customer, parent.c.issue_type)
             .select_from(issue.join(parent, parent.c.id == issue.c.parent_id)
                          .join(card, card.c.issue_id == parent.c.id)
                          .join(item, item.c.issue_id == issue.c.id)
                          .outerjoin(stage, sa.and_(stage.c.issue_id == issue.c.id, stage.c.team == issue.c.team,
                                                    stage.c.parent_id == parent.c.id))
                          .outerjoin(settings, sa.and_(settings.c.team == issue.c.team,
                                                       settings.c.project_id == parent.c.id)))
             .where(issue.c.issue_type.in_(("Эпик", "Epic")), issue.c.team.isnot(None), item.c.archived_at.is_(None),
                    sa.func.coalesce(issue.c.category, "").notin_(("archive", "archive_target")),
                    sa.func.coalesce(issue.c.status, "").notin_((
                        "Отменено", "Отменена", "Отменён", "Отклонено", "Отклонена", "Cancelled",
                        "Canceled", "Rejected", "Won't Do", "Won't Fix"))))
    groups = defaultdict(list)
    for row in db.execute(query):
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

    # Прежний выбор источника. У одной команды может быть несколько Delivery.
    def order(row):
        kind = row.kind or row.manual_stage or row.auto_stage
        return (kind != "delivery", row.status_category == "done", row.id != row.people_issue_id, row.key)

    values = []
    for (team, pid), group in groups.items():
        ids = selected.get((team, pid), set())
        chosen = [r for r in group if r.id in ids] if len(ids) == 1 else []
        row = chosen[0] if chosen else min(group, key=order)
        developer = row.developer_employee_id if row.developer_employee_id != row.assignee_employee_id else None
        values.append(dict(team=team, project_id=pid, assignee_employee_id=row.assignee_employee_id,
                           assignee_name=None if row.assignee_manual else row.assignee_display_name,
                           assignee_manual=bool(row.assignee_manual), developer_employee_id=developer,
                           customer=row.customer))
    if values:
        op.bulk_insert(people, values)


def downgrade():
    op.drop_table("team_project_people")
