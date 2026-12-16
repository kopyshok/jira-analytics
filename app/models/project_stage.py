"""Этап проекта внутри одной инициативы и одной команды."""
from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.base import TimestampMixin


class TeamProjectPlanning(Base):
    """Доступность проекта в подборе конкретной команды, независимо от квартала."""
    __tablename__ = "team_project_planning"

    team: Mapped[str] = mapped_column(String(200), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True)
    included: Mapped[bool] = mapped_column(Boolean)


class TeamProjectSettings(Base):
    """Источник подсказок Jira и приоритет до перехода на кварталы."""
    __tablename__ = "team_project_settings"

    team: Mapped[str] = mapped_column(String(200), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True)
    priority: Mapped[int | None] = mapped_column(Integer)
    people_issue_id: Mapped[str | None] = mapped_column(ForeignKey("issues.id", ondelete="SET NULL"))


class _ProjectPeople:
    team: Mapped[str] = mapped_column(String(200), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True)
    assignee_employee_id: Mapped[str | None] = mapped_column(ForeignKey("employees.id", ondelete="SET NULL"))
    developer_employee_id: Mapped[str | None] = mapped_column(ForeignKey("employees.id", ondelete="SET NULL"))
    # Для прежних назначений Jira могла вернуть только имя, без привязки к сотруднику.
    assignee_name: Mapped[str | None] = mapped_column(String(255))
    assignee_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    customer: Mapped[str | None] = mapped_column(Text)


class TeamProjectPeople(_ProjectPeople, Base):
    """Назначения до перехода на кварталы. Сохранены для сверки."""
    __tablename__ = "team_project_people"


class TeamProjectQuarter(_ProjectPeople, Base):
    """Назначения и приоритет проекта для всех черновиков одной команды за квартал."""
    __tablename__ = "team_project_quarters"

    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    quarter: Mapped[int] = mapped_column(Integer, primary_key=True)
    # NULL — прежнее назначение из задачи или этапа, [] — явно снятая группа.
    subgroup_ids: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    priority: Mapped[int | None] = mapped_column(Integer)
    assignee = relationship("Employee", foreign_keys="TeamProjectQuarter.assignee_employee_id")
    developer = relationship("Employee", foreign_keys="TeamProjectQuarter.developer_employee_id")


class ProjectStage(Base, TimestampMixin):
    __tablename__ = "project_stages"

    issue_id: Mapped[str] = mapped_column(String(36), ForeignKey("issues.id", ondelete="CASCADE"), primary_key=True)
    team: Mapped[str] = mapped_column(String(200), index=True)
    parent_id: Mapped[str] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(16))
    peer_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("issues.id", ondelete="SET NULL"), unique=True)
    expected: Mapped[str | None] = mapped_column(String(7))
    standalone: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[str] = mapped_column(String(36))
