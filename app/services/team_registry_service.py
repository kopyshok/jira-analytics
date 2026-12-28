"""Реестр команд: наполнение именами и настройки групп внутри команды."""

from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import EmployeeSubgroupShare, EmployeeTeam, Issue, Team, TeamSubgroup
from app.services.subgroup_resolver import SubgroupResolver
from app.services.subgroup_share_service import SubgroupShareService


def issue_team_names(db: Session) -> list[str]:
    """Имена команд, встречающиеся в задачах.

    Обычный DISTINCT на Postgres читает индекс по команде целиком — сотни
    тысяч задач ради нескольких десятков имён, а список нужен на каждом
    открытии страницы. Рекурсивный запрос прыгает по индексу от имени к
    следующему: шагов столько, сколько команд.
    """
    t = select(func.min(Issue.team).label("team")).cte("t", recursive=True)
    t = t.union_all(
        select(select(func.min(Issue.team)).where(Issue.team > t.c.team).scalar_subquery())
        .where(t.c.team.is_not(None))
    )
    return [name for (name,) in db.execute(select(t.c.team).where(t.c.team.is_not(None)))]


class TeamRegistryService:
    """Работа с реестром команд и группами внутри них."""

    def __init__(self, db: Session):
        self.db = db

    def sync_names(self) -> int:
        """Завести в реестре команды, встречающиеся в данных. Вернуть число новых."""
        known = {name for (name,) in self.db.query(Team.name).all()}

        found = {name for name in issue_team_names(self.db) if name}
        for (value,) in self.db.query(EmployeeTeam.team).distinct():
            if value:
                found.add(value)

        new_names = sorted(found - known)
        for name in new_names:
            self.db.add(Team(name=name))
        if new_names:
            self.db.commit()
        return len(new_names)

    def get(self, name: str) -> Optional[Team]:
        return self.db.query(Team).filter(Team.name == name).first()

    def set_has_subgroups(self, name: str, enabled: bool) -> Team:
        """Включить или выключить деление команды на группы.

        Выключение группы не удаляет: признак снят — разрезы скрыты, данные
        целы, включение возвращает всё как было. Это и есть путь отката.
        """
        team = self.get(name)
        if team is None:
            team = Team(name=name)
            self.db.add(team)
        team.has_subgroups = enabled
        self.db.commit()
        SubgroupResolver(self.db).recompute_effective(team=name)
        return team

    def set_counts_qa(self, name: str, enabled: bool) -> Team:
        """Включить или выключить учёт тестировщиков в сценариях команды.

        Часы внешнего тестировщика у сценариев не стираются: выключено — не
        действуют, включено — возвращаются.
        """
        team = self.get(name)
        if team is None:
            team = Team(name=name)
            self.db.add(team)
        team.counts_qa = enabled
        self.db.commit()
        return team

    def add_subgroup(self, name: str, subgroup_name: str) -> TeamSubgroup:
        team = self.get(name)
        if team is None:
            raise ValueError(f"Команда не найдена: {name}")
        group = TeamSubgroup(
            team_id=team.id, name=subgroup_name, sort_order=len(team.subgroups) + 1
        )
        self.db.add(group)
        self.db.commit()
        return group

    def rename_subgroup(self, subgroup_id: str, subgroup_name: str) -> TeamSubgroup:
        group = self.db.query(TeamSubgroup).filter(TeamSubgroup.id == subgroup_id).one()
        group.name = subgroup_name
        self.db.commit()
        return group

    def delete_subgroup(self, subgroup_id: str) -> None:
        """Удалить группу, сняв её с сотрудников и задач.

        Ссылки обнуляются здесь, а не через ``ON DELETE SET NULL``: в SQLite
        внешние ключи по умолчанию не проверяются, и каскад не сработал бы.
        """
        group = self.db.query(TeamSubgroup).filter(TeamSubgroup.id == subgroup_id).one()
        self.db.query(Issue).filter(
            Issue.assigned_subgroup_id == subgroup_id
        ).update({Issue.assigned_subgroup_id: None}, synchronize_session=False)
        # Запись без этой группы не даёт 100% — удалить целиком, человек
        # возвращается к предыдущей записи или попадает в «без группы».
        affected = (
            self.db.query(
                EmployeeSubgroupShare.employee_id,
                EmployeeSubgroupShare.team,
                EmployeeSubgroupShare.valid_from,
            )
            .filter(EmployeeSubgroupShare.subgroup_id == subgroup_id)
            .distinct()
            .all()
        )
        for emp_id, team, valid_from in affected:
            q = self.db.query(EmployeeSubgroupShare).filter(
                EmployeeSubgroupShare.employee_id == emp_id,
                EmployeeSubgroupShare.team == team,
            )
            q = (
                q.filter(EmployeeSubgroupShare.valid_from.is_(None))
                if valid_from is None
                else q.filter(EmployeeSubgroupShare.valid_from == valid_from)
            )
            q.delete(synchronize_session=False)
        team_name = group.team.name
        self.db.delete(group)
        self.db.commit()
        SubgroupResolver(self.db).recompute_effective(team=team_name)

    def assign_employee(
        self, employee_id: str, team: str, subgroup_id: Optional[str]
    ) -> None:
        """Первая группа сотрудника: запись «100 % с начала участия».

        Переводы и деление задаются датированными записями через
        ``SubgroupShareService``; здесь меняется только базовая запись.
        """
        svc = SubgroupShareService(self.db)
        if subgroup_id:
            svc.set_record(employee_id, team, None, {subgroup_id: 100})
            return
        try:
            svc.delete_record(employee_id, team, None)
        except LookupError:
            pass
