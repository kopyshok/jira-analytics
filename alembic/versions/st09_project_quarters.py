"""Разделить приоритет и назначения проекта по кварталам без изменения снимков."""
from collections import defaultdict
from datetime import date

import sqlalchemy as sa
from alembic import op

revision = "st09_project_quarters"
down_revision = "st08_team_project_people"
branch_labels = depends_on = None


def upgrade():
    target = op.create_table(
        "team_project_quarters",
        sa.Column("team", sa.String(200), primary_key=True),
        sa.Column("year", sa.Integer(), primary_key=True),
        sa.Column("quarter", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("priority", sa.Integer()),
        sa.Column("assignee_employee_id", sa.String(36), sa.ForeignKey("employees.id", ondelete="SET NULL")),
        sa.Column("developer_employee_id", sa.String(36), sa.ForeignKey("employees.id", ondelete="SET NULL")),
        sa.Column("assignee_name", sa.String(255)),
        sa.Column("assignee_manual", sa.Boolean(), nullable=False),
        sa.Column("customer", sa.Text()),
    )
    db = op.get_bind()
    meta = sa.MetaData()
    people = sa.Table("team_project_people", meta, autoload_with=db)
    settings = sa.Table("team_project_settings", meta, autoload_with=db)
    scenarios = sa.table("planning_scenarios", sa.column("team"), sa.column("year"), sa.column("quarter"))
    today = date.today()
    current = (today.year, (today.month - 1) // 3 + 1)
    periods = defaultdict(lambda: {current})
    for team, year, quarter in db.execute(sa.select(scenarios).distinct()):
        q = str(quarter or "").upper().removeprefix("Q")
        if team and year and q in ("1", "2", "3", "4"):
            periods[team].add((year, int(q)))

    # Назначение может быть без приоритета и наоборот. Сохраняем обе части.
    rows = {(r.team, r.project_id): dict(r._mapping, priority=None) for r in db.execute(sa.select(people))}
    for r in db.execute(sa.select(settings).where(settings.c.priority.isnot(None))):
        row = rows.setdefault((r.team, r.project_id), dict(
            team=r.team, project_id=r.project_id, assignee_employee_id=None, developer_employee_id=None,
            assignee_name=None, assignee_manual=False, customer=None,
        ))
        row["priority"] = r.priority
    copies = [dict(row, year=year, quarter=q) for (team, _), row in rows.items() for year, q in periods[team]]
    if copies:
        db.execute(target.insert(), copies)


def downgrade():
    op.drop_table("team_project_quarters")
