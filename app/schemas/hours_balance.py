"""Pydantic схемы виджета баланса часов."""

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


DayKind = Literal["norm", "overtime", "paid", "skip", "absence", "holiday"]


class PeriodInfo(BaseModel):
    from_: date = Field(serialization_alias="from")
    to: date
    working_days: int

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class TeamSummary(BaseModel):
    employees_count: int
    overtime_hours: float
    skip_hours: float
    net_balance: float
    paid_hours: float = 0.0  # оплаченные переработки: в остальные цифры не входят


class EmployeeBalance(BaseModel):
    id: str
    full_name: str
    role_label: str | None = None
    avatar_url: str | None = None
    initials: str
    balance_hours: float
    overtime_days: int
    overtime_hours: float
    skip_days: int
    skip_hours: float
    sparkline: list[float]
    left_at: date | None = None  # выбыл из выбранных команд с этой даты
    paid_days: int = 0
    paid_hours: float = 0.0
    reset_date: date | None = None  # отклонения до этой даты не учитываются


class SubgroupFlowItem(BaseModel):
    """Переток одной группы: ушло к соседям / пришло от них."""

    subgroup_id: str
    subgroup_name: str
    out_hours: float
    in_hours: float


class HoursBalanceResponse(BaseModel):
    period: PeriodInfo
    team_summary: TeamSummary
    employees: list[EmployeeBalance]
    # Переток внутри команды за то же окно. Пусто — деления на группы нет.
    subgroup_flow: list[SubgroupFlowItem] = []


class MonthlySummary(BaseModel):
    year: int
    month: int
    label: str
    balance: float
    overtime_days: int
    skip_days: int


class DailyEntry(BaseModel):
    day: date
    norm: float
    fact: float
    delta: float
    kind: DayKind
    absence_label: str | None = None
    paid_hours: float = 0.0  # оплаченная переработка дня; в delta не входит
    # Переработка дня без разнесённых часов управления: те в delta входят, сюда нет.
    overtime_hours: float = 0.0
    paid_by: str | None = None
    paid_at: datetime | None = None


class EmployeeInfo(BaseModel):
    id: str
    full_name: str
    role_label: str | None = None
    team_label: str | None = None
    avatar_url: str | None = None
    initials: str


class EmployeeKpi(BaseModel):
    balance_hours: float
    overtime_days: int
    overtime_hours: float
    skip_days: int
    skip_hours: float
    paid_days: int = 0
    paid_hours: float = 0.0


class ResetInfo(BaseModel):
    """Сброс отклонений: с какой даты идёт счёт, кто и когда поставил."""

    date: date
    by: str | None = None
    at: datetime | None = None


class EmployeeBalanceDetail(BaseModel):
    employee: EmployeeInfo
    period: PeriodInfo
    kpi: EmployeeKpi
    monthly: list[MonthlySummary]
    days: list[DailyEntry]
    reset: ResetInfo | None = None


class BalanceResetRequest(BaseModel):
    employee_ids: list[str] = Field(min_length=1)
    reset_date: date | None  # None — убрать сброс


class PaidDayRequest(BaseModel):
    day: date
    paid: bool
