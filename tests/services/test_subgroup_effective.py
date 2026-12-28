"""Материализованная действующая группа задачи.

Пересчёт обязан давать ровно то же, что даёт лесенка построчно, иначе витрины
и стопка разбора начнут расходиться.
"""

from datetime import date, datetime

import pytest

from app.models import Employee, EmployeeTeam, Issue, Project, Team, TeamSubgroup
from app.services.subgroup_resolver import SubgroupResolver
from tests.subgroup_fixtures import share

TEAM = "Команда 1С (Бухгалтерия)"
OTHER_TEAM = "Команда 2"


@pytest.fixture
def setup(db_session):
    db_session.add(Project(id="p1", jira_project_id="1", key="OS", name="OS"))
    team = Team(name=TEAM, has_subgroups=True)
    db_session.add(team)
    db_session.flush()
    calc = TeamSubgroup(team_id=team.id, name="Расчёты", sort_order=1)
    integ = TeamSubgroup(team_id=team.id, name="Интеграции", sort_order=2)
    db_session.add_all([calc, integ])
    emp = Employee(jira_account_id="acc-1", display_name="Иванов")
    db_session.add(emp)
    db_session.flush()
    db_session.add(EmployeeTeam(employee_id=emp.id, team=TEAM, is_primary=True))
    db_session.add(share(emp.id, TEAM, integ.id))
    db_session.commit()
    return {"team": team, "calc": calc, "integ": integ, "emp": emp}


def _issue(db_session, key, team=TEAM, **kw):
    issue = Issue(
        jira_issue_id=key,
        key=key,
        summary=key,
        issue_type="Task",
        status="Open",
        project_id="p1",
        team=team,
        **kw,
    )
    db_session.add(issue)
    db_session.commit()
    return issue


def test_matches_row_by_row_resolution(db_session, setup):
    parent = _issue(db_session, "OS-1", assigned_subgroup_id=setup["calc"].id)
    child = _issue(db_session, "OS-2", parent_id=parent.id)
    guessed = _issue(db_session, "OS-3", assignee_account_id="acc-1")
    orphan = _issue(db_session, "OS-4")

    SubgroupResolver(db_session).recompute_effective()
    db_session.expire_all()

    assert parent.effective_subgroup_id == setup["calc"].id     # явно
    assert child.effective_subgroup_id == setup["calc"].id      # от родителя
    assert guessed.effective_subgroup_id == setup["integ"].id   # по исполнителю
    assert orphan.effective_subgroup_id is None


def test_other_team_untouched(db_session, setup):
    alien = _issue(
        db_session, "OS-9", team=OTHER_TEAM, assigned_subgroup_id=setup["calc"].id
    )

    SubgroupResolver(db_session).recompute_effective()
    db_session.expire_all()

    assert alien.effective_subgroup_id is None


def test_disabling_flag_clears_column(db_session, setup):
    issue = _issue(db_session, "OS-5", assigned_subgroup_id=setup["calc"].id)
    SubgroupResolver(db_session).recompute_effective()
    db_session.expire_all()
    assert issue.effective_subgroup_id == setup["calc"].id

    setup["team"].has_subgroups = False
    db_session.commit()
    SubgroupResolver(db_session).recompute_effective()
    db_session.expire_all()

    assert issue.effective_subgroup_id is None


def test_second_pass_writes_nothing(db_session, setup):
    _issue(db_session, "OS-6", assigned_subgroup_id=setup["calc"].id)
    _issue(db_session, "OS-7", assignee_account_id="acc-1")

    assert SubgroupResolver(db_session).recompute_effective() == 2
    assert SubgroupResolver(db_session).recompute_effective() == 0


def test_single_team_scope(db_session, setup):
    """Пересчёт по одной команде не трогает задачи остальных."""
    other = Team(name=OTHER_TEAM, has_subgroups=True)
    db_session.add(other)
    db_session.flush()
    grp = TeamSubgroup(team_id=other.id, name="Прочее", sort_order=1)
    db_session.add(grp)
    db_session.commit()

    mine = _issue(db_session, "OS-10", assigned_subgroup_id=setup["calc"].id)
    theirs = _issue(db_session, "OS-11", team=OTHER_TEAM, assigned_subgroup_id=grp.id)

    SubgroupResolver(db_session).recompute_effective(team=TEAM)
    db_session.expire_all()

    assert mine.effective_subgroup_id == setup["calc"].id
    assert theirs.effective_subgroup_id is None


def test_guess_on_date_materialized(db_session, setup):
    """Пересчёт угадывает группу на дату так же, как лесенка построчно."""
    moved = Employee(jira_account_id="acc-moved", display_name="Переведённый")
    shared = Employee(jira_account_id="acc-shared", display_name="Общий")
    db_session.add_all([moved, shared])
    db_session.flush()
    db_session.add_all([
        EmployeeTeam(employee_id=moved.id, team=TEAM, is_primary=True),
        EmployeeTeam(employee_id=shared.id, team=TEAM, is_primary=True),
        share(moved.id, TEAM, setup["calc"].id),
        share(moved.id, TEAM, setup["integ"].id, valid_from=date(2026, 11, 15)),
        share(shared.id, TEAM, setup["calc"].id, 60),
        share(shared.id, TEAM, setup["integ"].id, 40),
    ])
    db_session.commit()
    closed = _issue(
        db_session, "OS-20", assignee_account_id="acc-moved",
        status_category="done", resolved_at=datetime(2026, 11, 1, 12, 0),
    )
    open_ = _issue(db_session, "OS-21", assignee_account_id="acc-moved")
    split = _issue(db_session, "OS-22", assignee_account_id="acc-shared")

    resolver = SubgroupResolver(db_session, today=date(2026, 12, 1))
    expected = {
        i.id: resolver.resolve_for_issue(i).subgroup_id for i in (closed, open_, split)
    }
    resolver.recompute_effective()
    db_session.expire_all()

    assert closed.effective_subgroup_id == setup["calc"].id
    assert open_.effective_subgroup_id == setup["integ"].id
    assert split.effective_subgroup_id is None
    assert {
        i.id: i.effective_subgroup_id for i in (closed, open_, split)
    } == expected


def test_team_without_subgroups_clears_tail_without_reading_all_issues(db_session, setup):
    """Команда без деления: хвост убирается одним запросом, задачи не перечитываются."""
    from sqlalchemy import event

    mine = _issue(db_session, "OS-30", assigned_subgroup_id=setup["calc"].id)
    SubgroupResolver(db_session).recompute_effective()
    stale = _issue(db_session, "OS-31", team=OTHER_TEAM)
    stale.effective_subgroup_id = setup["calc"].id
    db_session.commit()

    statements: list[str] = []

    def _hook(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _hook)
    try:
        changed = SubgroupResolver(db_session).recompute_effective(team=OTHER_TEAM)
    finally:
        event.remove(engine, "before_cursor_execute", _hook)
    db_session.expire_all()

    assert changed == 1
    assert stale.effective_subgroup_id is None
    assert mine.effective_subgroup_id == setup["calc"].id
    assert not [s for s in statements if s.lstrip().upper().startswith("SELECT") and "FROM issues" in s]
