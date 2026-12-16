"""Оценка проекта одной командой, отдельно от полей Jira и распределения ресурсов."""
from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, JSON
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base
from app.models.base import TimestampMixin, generate_uuid


class TeamEstimate(Base, TimestampMixin):
    __tablename__ = "team_project_estimates"
    __table_args__ = (UniqueConstraint("team","year","quarter","project_id","scope"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("issues.id"))
    team: Mapped[str] = mapped_column(String(200))
    year: Mapped[int] = mapped_column(Integer)
    quarter: Mapped[int] = mapped_column(Integer)
    scope: Mapped[str] = mapped_column(String(50))
    version: Mapped[str] = mapped_column(String(36), default=generate_uuid)
    hours: Mapped[dict] = mapped_column(JSON)
