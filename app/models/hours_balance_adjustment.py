"""Ручные правки баланса часов: сброс отклонений до даты и оплаченные дни."""
from datetime import date
from typing import Optional

from sqlalchemy import Date, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.base import TimestampMixin, generate_uuid


class HoursBalanceReset(Base, TimestampMixin):
    """Дата, с которой у сотрудника считаются отклонения; всё раньше — не в балансе."""

    __tablename__ = "hours_balance_resets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    employee_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    reset_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Имя, а не ссылка на учётку: подпись «кто поставил» переживает удаление пользователя.
    set_by_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class HoursBalancePaidDay(Base, TimestampMixin):
    """Переработка этого дня оплачена: часы сверх нормы в баланс и счётчики не идут."""

    __tablename__ = "hours_balance_paid_days"
    __table_args__ = (UniqueConstraint("employee_id", "day", name="uq_hours_balance_paid_day"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    employee_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("employees.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    set_by_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
