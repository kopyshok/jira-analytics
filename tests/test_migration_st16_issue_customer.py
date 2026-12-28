"""st15 + st16: копии заказчика у проектов сбрасываются только там, где он
известен из Jira, а заказчик из строк бэклога становится значением карточки."""
from pathlib import Path
from runpy import run_path

from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.models import BacklogItem, Issue, Project
from app.models.project_stage import TeamProjectQuarter


def migrate(db):
    for name in ("st15_project_customer_from_jira", "st16_issue_customer"):
        script = run_path(str(Path(__file__).parents[1] / f"alembic/versions/{name}.py"))
        with Operations.context(MigrationContext.configure(db.connection())):
            script["upgrade"]()
    db.expire_all()


def test_copies_reset_where_jira_knows_customer(db_session):
    db = db_session
    db.add(Project(id="p", key="T", jira_project_id="jp", name="Test"))
    db.flush()
    cards = {"known": ("Из Jira", False), "empty": (None, False), "manual": ("Ручной", True)}
    for key, (customer, manual) in cards.items():
        db.add(Issue(id=key, key=key, jira_issue_id=key, summary=key, project_id="p", status="Open",
                     issue_type="Инициатива"))
        db.flush()
        db.add(BacklogItem(issue_id=key, title=key, customer=customer, customer_manual=manual))
        db.add(TeamProjectQuarter(team="A", project_id=key, year=2027, quarter=1, customer="У команды"))
    db.commit()

    migrate(db)
    migrate(db)

    kept = dict(db.query(TeamProjectQuarter.project_id, TeamProjectQuarter.customer))
    assert kept == {"known": None, "empty": "У команды", "manual": None}
    # Ручной выбор за значение из Jira не выдаём.
    jira = dict(db.query(Issue.id, Issue.customer_display_name))
    assert jira == {"known": "Из Jira", "empty": None, "manual": None}
