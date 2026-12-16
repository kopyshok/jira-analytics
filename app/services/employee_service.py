"""Пересчёт активности сотрудников по списаниям, включая проектную работу."""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models import Employee, Issue, Worklog
from app.services.categories import employee_work_categories


@dataclass
class RecalcStats:
    """Сводка пересчёта активных сотрудников."""

    activated: int
    deactivated: int
    total_active: int


class EmployeeService:
    """Сервис операций над employees."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def recalc_active_by_categories(self) -> RecalcStats:
        # Issue.category — денормализованная «эффективная» категория
        # (наследуется от родителя в scope-дереве), в отличие от
        # Issue.assigned_category (ручная метка на конкретной задаче).
        # У абсолютного большинства задач assigned_category=NULL, поэтому
        # фильтр по ней отсекал бы все ворклоги.
        active_ids = {
            row[0]
            for row in self.db.query(Worklog.employee_id)
            .join(Issue, Worklog.issue_id == Issue.id)
            .filter(Issue.category.in_(employee_work_categories()))
            .distinct()
            .all()
        }

        before = {
            e.id: e.is_active for e in self.db.query(Employee).all()
        }

        activated = 0
        deactivated = 0
        for emp_id, was_active in before.items():
            target_state = emp_id in active_ids
            if target_state == was_active:
                continue
            self.db.query(Employee).filter(Employee.id == emp_id).update(
                {"is_active": target_state},
                synchronize_session=False,
            )
            if target_state:
                activated += 1
            else:
                deactivated += 1

        self.db.commit()
        return RecalcStats(
            activated=activated,
            deactivated=deactivated,
            total_active=len(active_ids),
        )
