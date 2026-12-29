"""Планировщик ставит задачи в работу по приоритету: 1 — высший, 10 — низший.

Порядок строк сценария решает только при равном приоритете.
"""
from app.models import ResourcePlanAssignment, ScenarioAllocation
from app.services.resource_planning_service import ResourcePlanningService
from tests.services.xteam_factory import add_item, make_employee, make_plan


def _starts(db, rows):
    """rows: (название, приоритет) сверху вниз, как в сценарии. Все — одному разработчику."""
    make_employee(db, "Шутов", "T")
    scenario, plan = make_plan(db, "T")
    items = []
    for order, (title, priority) in enumerate(rows, 1):
        item = add_item(db, scenario, title, dev=16, priority=priority)
        db.query(ScenarioAllocation).filter_by(backlog_item_id=item.id).one().sort_order = order
        items.append(item)
    db.commit()
    ResourcePlanningService(db).compute_schedule(plan.id)
    starts = {i.title: db.query(ResourcePlanAssignment).filter_by(
        plan_id=plan.id, backlog_item_id=i.id, phase="dev").one().start_date for i in items}
    return sorted(starts, key=starts.get)


def test_priority_beats_scenario_order(db_session):
    rows = [("Восьмая", 8), ("Без приоритета", None), ("Третья", 3), ("Первая", 1)]
    assert _starts(db_session, rows) == ["Первая", "Третья", "Восьмая", "Без приоритета"]


def test_equal_priority_keeps_scenario_order(db_session):
    rows = [("Я", 3), ("А", 3), ("Б", 3)]
    assert _starts(db_session, rows) == ["Я", "А", "Б"]
