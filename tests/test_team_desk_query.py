"""Срез задач рабочего стола тимлида."""
import uuid
from datetime import date, datetime, timedelta

from app.models import Employee, Issue, Project, Worklog
from app.services.team_desk.query import build_overview


def _project(db_session) -> Project:
    project = Project(
        id=str(uuid.uuid4()),
        jira_project_id=str(uuid.uuid4()),
        key=f"OS{uuid.uuid4().hex[:4]}",
        name="OS",
    )
    db_session.add(project)
    db_session.flush()
    return project


def _issue(db_session, project, key, **kw) -> Issue:
    row = Issue(
        id=str(uuid.uuid4()),
        jira_issue_id=str(uuid.uuid4()),
        key=key,
        summary=kw.pop("summary", key),
        issue_type=kw.pop("issue_type", "Задача"),
        status=kw.pop("status", "В РАБОТЕ"),
        project_id=project.id,
        **kw,
    )
    db_session.add(row)
    db_session.flush()
    return row


def _employee(db_session, account_id, name) -> Employee:
    emp = Employee(
        id=str(uuid.uuid4()),
        jira_account_id=account_id,
        display_name=name,
    )
    db_session.add(emp)
    db_session.flush()
    return emp


def test_issue_has_developer_and_dev_estimate(db_session):
    project = _project(db_session)
    _issue(
        db_session, project, "OS-1",
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=16.0,
    )
    db_session.commit()

    loaded = db_session.query(Issue).filter_by(key="OS-1").one()
    assert loaded.developer_display_name == "Шутов Сергей"
    assert loaded.developer_account_id == "acc-1"
    assert loaded.dev_est_hours == 16.0


def test_overview_groups_issues_by_developer(db_session):
    project = _project(db_session)
    emp = _employee(db_session, "acc-1", "Шутов Сергей")
    issue = _issue(
        db_session, project, "OS-1",
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=6.0,
        status_changed_at=datetime.utcnow() - timedelta(days=9),
    )
    db_session.add(
        Worklog(
            id=str(uuid.uuid4()),
            jira_worklog_id=str(uuid.uuid4()),
            issue_id=issue.id,
            employee_id=emp.id,
            hours=9.0,
            time_spent_seconds=9 * 3600,
            started_at=datetime.utcnow(),
        )
    )
    db_session.commit()

    result = build_overview(db_session, developer_ids=["acc-1"])

    assert len(result["developers"]) == 1
    dev = result["developers"][0]
    assert dev["display_name"] == "Шутов Сергей"
    assert dev["total_issues"] == 1
    assert dev["in_dev"] == 1
    assert dev["fact_hours"] == 9.0
    assert dev["est_hours"] == 6.0

    row = result["issues"][0]
    assert row["key"] == "OS-1"
    assert "over" in row["flags"]
    assert "stale" in row["flags"]
    assert row["fact_by_person"] == [{"name": "Шутов Сергей", "hours": 9.0}]


def test_subtask_does_not_double_count(db_session):
    """Подзадача — декомпозиция: её оценка живёт в родителе, счётчик не растёт."""
    project = _project(db_session)
    emp = _employee(db_session, "acc-1", "Шутов Сергей")
    parent = _issue(
        db_session, project, "OS-10",
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=40.0,
    )
    child = _issue(
        db_session, project, "OS-11",
        issue_type="Подзадача",
        parent_id=parent.id,
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=8.0,
    )
    # Часы списаны в подзадачу — факт всё равно должен приехать к родителю.
    db_session.add(
        Worklog(
            id=str(uuid.uuid4()),
            jira_worklog_id=str(uuid.uuid4()),
            issue_id=child.id,
            employee_id=emp.id,
            hours=5.0,
            time_spent_seconds=5 * 3600,
            started_at=datetime.utcnow(),
        )
    )
    db_session.commit()

    result = build_overview(db_session, developer_ids=["acc-1"])
    dev = result["developers"][0]
    assert dev["total_issues"] == 1
    assert dev["est_hours"] == 40.0
    assert dev["fact_hours"] == 5.0

    rows = {r["key"]: r for r in result["issues"]}
    assert rows["OS-10"]["is_standalone"] is True
    assert rows["OS-10"]["fact_hours"] == 5.0
    assert rows["OS-10"]["fact_by_person"] == [{"name": "Шутов Сергей", "hours": 5.0}]
    assert rows["OS-11"]["is_standalone"] is False
    # у родителя одна подзадача на 8 ч против оценки 40 ч
    assert "childgap" in rows["OS-10"]["flags"]
    assert "decomp" not in rows["OS-10"]["flags"]


def _worklog(db_session, issue, employee, hours):
    db_session.add(
        Worklog(
            id=str(uuid.uuid4()),
            jira_worklog_id=str(uuid.uuid4()),
            issue_id=issue.id,
            employee_id=employee.id,
            hours=hours,
            time_spent_seconds=int(hours * 3600),
            started_at=datetime.utcnow(),
        )
    )
    db_session.flush()


def test_fact_takes_only_owner_hours(db_session):
    """Факт — часы владельца. Тестировщик и аналитик в разделе не участвуют."""
    project = _project(db_session)
    owner = _employee(db_session, "acc-1", "Шутов Сергей")
    owner.role = "dev"
    qa = _employee(db_session, "acc-qa", "Ганиева Марина")
    qa.role = "qa"
    analyst = _employee(db_session, "acc-an", "Фокеева Наталья")
    analyst.role = "analyst"
    task = _issue(
        db_session, project, "OS-50",
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=40.0,
    )
    child = _issue(
        db_session, project, "OS-51",
        issue_type="Подзадача", status="ГОТОВО",
        parent_id=task.id,
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=16.0,
    )
    _worklog(db_session, task, owner, 4.0)
    _worklog(db_session, child, owner, 35.0)
    _worklog(db_session, task, qa, 49.5)
    _worklog(db_session, task, analyst, 1.0)
    db_session.commit()

    result = build_overview(db_session, developer_ids=["acc-1"])
    row = {r["key"]: r for r in result["issues"]}["OS-50"]
    # 4 своих в задаче + 35 своих в подзадаче; 50.5 ч чужих ролей отброшены.
    assert row["fact_hours"] == 39.0
    assert row["alien_hours"] == 0
    assert row["fact_by_person"] == [{"name": "Шутов Сергей", "hours": 39.0}]
    assert "over" not in row["flags"]
    assert result["developers"][0]["fact_hours"] == 39.0


def test_other_developer_hours_are_a_problem(db_session):
    """Часы другого разработчика — замечание, а не факт владельца."""
    project = _project(db_session)
    owner = _employee(db_session, "acc-1", "Шутов Сергей")
    owner.role = "dev"
    other = _employee(db_session, "acc-2", "Болдонов Алексей")
    other.role = "dev"
    task = _issue(
        db_session, project, "OS-60",
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=10.0,
    )
    _worklog(db_session, task, owner, 6.0)
    _worklog(db_session, task, other, 5.0)
    db_session.commit()

    row = {
        r["key"]: r
        for r in build_overview(db_session, developer_ids=["acc-1"])["issues"]
    }["OS-60"]
    assert row["fact_hours"] == 6.0
    assert row["alien_hours"] == 5.0
    assert "alien" in row["flags"]
    assert row["fact_by_person"] == [
        {"name": "Шутов Сергей", "hours": 6.0},
        {"name": "Болдонов Алексей", "hours": 5.0},
    ]


def test_status_counts_match_total_issues(db_session):
    """Разбивка по статусам сходится с общим числом задач и не считает подзадачи."""
    project = _project(db_session)
    for key, status in (
        ("OS-30", "В РАБОТЕ"),
        ("OS-31", "Ожидает помещения"),
        ("OS-32", "Ожидает помещения"),
        ("OS-33", "Ожидает тестирования"),
    ):
        _issue(
            db_session, project, key, status=status,
            developer_account_id="acc-1",
            developer_display_name="Шутов Сергей",
            dev_est_hours=8.0,
        )
    parent = db_session.query(Issue).filter_by(key="OS-30").one()
    # Подзадача в разбивку идти не должна: её оценка живёт в родителе.
    _issue(
        db_session, project, "OS-34",
        issue_type="Подзадача", status="Ожидает помещения",
        parent_id=parent.id,
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=4.0,
    )
    db_session.commit()

    dev = build_overview(db_session, developer_ids=["acc-1"])["developers"][0]
    assert dev["status_counts"] == {
        "В РАБОТЕ": 1,
        "Ожидает помещения": 2,
        "Ожидает тестирования": 1,
    }
    assert sum(dev["status_counts"].values()) == dev["total_issues"]


def test_in_progress_counts_only_hands_on_work(db_session):
    """Лимит одновременной работы считает «В РАБОТЕ», а не всю группу «у него»."""
    project = _project(db_session)
    for key, status in (
        ("OS-40", "В РАБОТЕ"),
        ("OS-41", "В РАБОТЕ"),
        ("OS-42", "КОД-РЕВЬЮ"),
        ("OS-43", "Ожидает помещения"),
    ):
        _issue(
            db_session, project, key, status=status,
            developer_account_id="acc-1",
            developer_display_name="Шутов Сергей",
            dev_est_hours=8.0,
        )
    db_session.commit()

    dev = build_overview(db_session, developer_ids=["acc-1"])["developers"][0]
    # Все четыре статуса — группа «у разработчика», но руками делаются две.
    assert dev["in_dev"] == 4
    assert dev["in_progress"] == 2


def test_subtask_without_parent_in_slice_is_an_error(db_session):
    """Родителя в срезе нет — связь порвана: подзадача считается сама и подсвечена."""
    project = _project(db_session)
    parent = _issue(
        db_session, project, "OS-20", status="ГОТОВО",
        developer_account_id="acc-9",
        developer_display_name="Другой человек",
        dev_est_hours=40.0,
    )
    _issue(
        db_session, project, "OS-21",
        issue_type="Подзадача",
        parent_id=parent.id,
        developer_account_id="acc-1",
        developer_display_name="Шутов Сергей",
        dev_est_hours=8.0,
    )
    db_session.commit()

    result = build_overview(db_session, developer_ids=["acc-1"])
    row = result["issues"][0]

    assert row["key"] == "OS-21"
    assert row["is_standalone"] is True
    assert "orphan" in row["flags"]
    assert result["developers"][0]["total_issues"] == 1
    assert result["developers"][0]["est_hours"] == 8.0


def test_research_issue_taken_by_assignee(db_session):
    project = _project(db_session)
    _issue(
        db_session, project, "OS-20",
        issue_type="Research",
        assignee_account_id="acc-1",
        assignee_display_name="Шутов Сергей",
    )
    db_session.commit()

    result = build_overview(db_session, developer_ids=["acc-1"])
    row = result["issues"][0]

    assert row["is_analysis"] is True
    assert row["developer_name"] == "Шутов Сергей"
    assert "noest" not in row["flags"]


def test_closed_issues_hidden_when_only_open(db_session):
    project = _project(db_session)
    _issue(
        db_session, project, "OS-30", status="ГОТОВО",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=4.0,
    )
    db_session.commit()

    assert build_overview(db_session, developer_ids=["acc-1"])["issues"] == []
    full = build_overview(db_session, developer_ids=["acc-1"], only_open=False)
    assert len(full["issues"]) == 1


def test_hidden_statuses_are_not_shown(db_session):
    """Backlog по умолчанию не показывается: задача ещё не взята в работу."""
    project = _project(db_session)
    _issue(
        db_session, project, "OS-50", status="Backlog",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=8.0,
    )
    _issue(
        db_session, project, "OS-51", status="К выполнению",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=4.0,
    )
    db_session.commit()

    # ни в «открытых сейчас», ни во «всех задачах»
    for only_open in (True, False):
        result = build_overview(db_session, ["acc-1"], only_open=only_open)
        assert [i["key"] for i in result["issues"]] == ["OS-51"]
        assert result["developers"][0]["total_issues"] == 1


def test_done_subtask_shown_under_open_parent(db_session):
    """Родитель в работе, декомпозиция закрыта — она должна быть видна справочно."""
    project = _project(db_session)
    parent = _issue(
        db_session, project, "OS-60",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=40.0,
    )
    _issue(
        db_session, project, "OS-61", status="ГОТОВО",
        issue_type="Подзадача", parent_id=parent.id,
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=8.0,
    )
    db_session.commit()

    shown = build_overview(db_session, developer_ids=["acc-1"])
    assert sorted(i["key"] for i in shown["issues"]) == ["OS-60", "OS-61"]
    # Счётчики и суммы от справочной строки не двигаются.
    assert shown["developers"][0]["total_issues"] == 1
    assert shown["developers"][0]["est_hours"] == 40.0

    hidden = build_overview(db_session, ["acc-1"], show_done_subtasks=False)
    assert [i["key"] for i in hidden["issues"]] == ["OS-60"]
    assert hidden["developers"][0]["total_issues"] == 1


def test_done_subtask_without_parent_in_slice_stays_hidden(db_session):
    """Родителя в срезе нет — закрытая подзадача уже не про декомпозицию."""
    project = _project(db_session)
    parent = _issue(
        db_session, project, "OS-70", status="ГОТОВО",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=40.0,
    )
    _issue(
        db_session, project, "OS-71", status="ГОТОВО",
        issue_type="Подзадача", parent_id=parent.id,
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=8.0,
    )
    db_session.commit()

    assert build_overview(db_session, developer_ids=["acc-1"])["issues"] == []


def test_period_window_adds_created_and_closed(db_session):
    """Окно периода: закрытые и созданные внутри окна плюс всё открытое сейчас."""
    project = _project(db_session)
    inside = datetime(2026, 8, 5)
    before = datetime(2026, 5, 5)
    _issue(
        db_session, project, "OS-80", status="ГОТОВО",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=4.0, jira_created_at=before, resolved_at=inside,
    )
    _issue(
        db_session, project, "OS-81", status="ГОТОВО",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=4.0, jira_created_at=before, resolved_at=before,
    )
    _issue(
        db_session, project, "OS-82", status="ГОТОВО",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=4.0, jira_created_at=inside, resolved_at=None,
    )
    _issue(
        db_session, project, "OS-83",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=4.0, jira_created_at=before,
    )
    db_session.commit()

    result = build_overview(
        db_session, ["acc-1"],
        period_start=date(2026, 7, 1), period_end=date(2026, 9, 30),
    )
    # OS-81 закрыта до окна и создана до окна — её в срезе быть не должно.
    assert sorted(i["key"] for i in result["issues"]) == ["OS-80", "OS-82", "OS-83"]


def test_reviewed_flag_hidden_until_asked(db_session, seed_user):
    from app.services.team_desk.marks import mark_reviewed

    project = _project(db_session)
    issue = _issue(
        db_session, project, "OS-40",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=6.0,
        status_changed_at=datetime.utcnow() - timedelta(days=9),
    )
    db_session.commit()
    mark_reviewed(db_session, issue.id, "stale", signature="В РАБОТЕ",
                  comment="согласовано", user_id=seed_user.id)

    # Переключатель выключен — признака нет ни в проблемных, ни в просмотренных:
    # приглушённый значок на экране означал бы «показывать просмотренные».
    hidden = build_overview(db_session, developer_ids=["acc-1"])["issues"][0]
    assert "stale" not in hidden["flags"]
    assert hidden["reviewed"] == []

    shown = build_overview(db_session, developer_ids=["acc-1"], show_reviewed=True)
    assert "stale" in shown["issues"][0]["flags"]
    assert shown["issues"][0]["reviewed"][0]["comment"] == "согласовано"


# ── Подзадача — отдельная работа с квартала отсечки (по умолчанию 4 кв. 2026) ──

OLD = datetime(2026, 9, 15)
NEW = datetime(2026, 10, 15)


def _family(db_session, child_created, **child_kw):
    """Задача OS-70 (оценка 10 ч) и подзадача OS-71 без оценки; часы: 4 и 10."""
    project = _project(db_session)
    owner = _employee(db_session, "acc-1", "Шутов Сергей")
    owner.role = "dev"
    parent = _issue(
        db_session, project, "OS-70",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=10.0, jira_created_at=OLD,
    )
    child_kw.setdefault("developer_account_id", "acc-1")
    child_kw.setdefault("developer_display_name", "Шутов Сергей")
    child = _issue(
        db_session, project, "OS-71",
        issue_type="Подзадача", parent_id=parent.id,
        jira_created_at=child_created, **child_kw,
    )
    _worklog(db_session, parent, owner, 4.0)
    _worklog(db_session, child, owner, 10.0)
    db_session.commit()
    return parent, child


def _by_key(result):
    return {r["key"]: r for r in result["issues"]}


def test_new_subtask_is_separate_work(db_session):
    """Создана с квартала отсечки — считается сама, в факт родителя не идёт."""
    _family(db_session, NEW)

    result = build_overview(db_session, developer_ids=["acc-1"])
    rows = _by_key(result)
    child, parent = rows["OS-71"], rows["OS-70"]

    assert child["is_separate_subtask"] is True
    assert child["is_subtask"] is False
    assert child["is_standalone"] is True
    assert child["fact_hours"] == 10.0
    # оценку отдельной подзадаче не ставят, родитель у неё законный
    assert "noest" not in child["flags"]
    assert "orphan" not in child["flags"]

    # 4 ч своих: с 10 ч подзадачи был бы перерасход оценки в 10 ч
    assert parent["fact_hours"] == 4.0
    assert "over" not in parent["flags"]
    assert "childgap" not in parent["flags"]

    dev = result["developers"][0]
    assert dev["total_issues"] == 2
    assert dev["fact_hours"] == 14.0
    assert dev["est_hours"] == 10.0


def test_old_subtask_stays_decomposition(db_session):
    """Создана до квартала отсечки — прежние правила, цифры прошлого не едут."""
    _family(db_session, OLD)

    result = build_overview(db_session, developer_ids=["acc-1"])
    rows = _by_key(result)
    assert rows["OS-71"]["is_subtask"] is True
    assert rows["OS-71"]["is_separate_subtask"] is False
    assert rows["OS-71"]["is_standalone"] is False
    assert rows["OS-70"]["fact_hours"] == 14.0
    assert "over" in rows["OS-70"]["flags"]
    assert "childgap" in rows["OS-70"]["flags"]
    assert result["developers"][0]["total_issues"] == 1


def test_empty_cutoff_keeps_every_subtask_as_decomposition(db_session):
    from app.services.team_desk.config import load_config, save_config

    cfg = load_config(db_session)
    cfg.subtask_cutoff = ""
    save_config(db_session, cfg)
    _family(db_session, NEW)

    rows = _by_key(build_overview(db_session, developer_ids=["acc-1"]))
    assert rows["OS-71"]["is_subtask"] is True
    assert rows["OS-71"]["is_separate_subtask"] is False
    assert rows["OS-70"]["fact_hours"] == 14.0


def test_decomposition_not_expected_after_cutoff(db_session):
    """«Без декомпозиции» ждём только от задач, заведённых до отсечки."""
    project = _project(db_session)
    for key, created in (("OS-72", OLD), ("OS-73", NEW)):
        _issue(
            db_session, project, key,
            developer_account_id="acc-1", developer_display_name="Шутов Сергей",
            dev_est_hours=40.0, jira_created_at=created,
        )
    db_session.commit()

    rows = _by_key(build_overview(db_session, developer_ids=["acc-1"]))
    assert "decomp" in rows["OS-72"]["flags"]
    assert "decomp" not in rows["OS-73"]["flags"]


def test_done_subtasks_bring_back_only_decomposition(db_session):
    """Закрытая отдельная подзадача в срез открытых не возвращается."""
    project = _project(db_session)
    parent = _issue(
        db_session, project, "OS-74",
        developer_account_id="acc-1", developer_display_name="Шутов Сергей",
        dev_est_hours=8.0,
    )
    for key, created in (("OS-75", OLD), ("OS-76", NEW)):
        _issue(
            db_session, project, key,
            issue_type="Подзадача", status="ГОТОВО", parent_id=parent.id,
            developer_account_id="acc-1", developer_display_name="Шутов Сергей",
            jira_created_at=created,
        )
    db_session.commit()

    result = build_overview(db_session, developer_ids=["acc-1"])
    assert sorted(_by_key(result)) == ["OS-74", "OS-75"]


def test_subtask_without_developer_follows_parent(db_session):
    """Поле «Разработчик» в подзадаче пустое — она числится за разработчиком
    родителя, иначе под своей задачей её не видно."""
    _family(db_session, NEW, developer_account_id=None, developer_display_name=None)

    result = build_overview(db_session, developer_ids=["acc-1"])
    child = _by_key(result)["OS-71"]
    assert child["developer_id"] == "acc-1"
    assert child["developer_name"] == "Шутов Сергей"
    assert child["fact_hours"] == 10.0
    # чужой разработчик родителя — подзадача в срез не попадает
    assert build_overview(db_session, developer_ids=["acc-2"])["issues"] == []
