from datetime import date, datetime

from pydantic import BaseModel, Field


# ── Widget 1: Projects overview ──────────────────────────────────────────────

class ProjectAssignee(BaseModel):
    initials: str
    color: str  # hex, для аватара (от роли сотрудника либо генерим)


class ProjectItem(BaseModel):
    quarter_results: list[dict] = Field(default_factory=list)
    issue_key: str
    title: str
    status: str                     # имя статуса из Jira (например, "В работе")
    status_category: str            # 'done' | 'indeterminate' | 'new' | 'overdue'
    plan_hours: float
    fact_hours: float
    delta_hours: float              # fact - plan
    subtasks_done: int
    subtasks_total: int
    assignees: list[ProjectAssignee]   # top-3 по часам
    assignees_total: int               # всего сотрудников касавшихся эпика
    due_date: date | None
    days_to_due: int | None            # negative = overdue, None = no due
    trend_hours_week: float            # часы за последние 7 дней
    trend_dir: str                     # 'up' | 'down' | 'flat'
    forecast_close_date: date | None
    forecast_in_quarter: bool          # успевает ли к концу квартала
    silent_days: int | None            # дни с последнего ворклога (0 — сегодня; None — списаний не было)
    weekly_activity: list[float]       # 8 точек спарклайна (часы/неделю с конца периода назад)
    team_fact_hours: float = 0.0       # часы команды по эпику (включая детей)
    alien_fact_hours: float = 0.0      # часы помощников извне
    alien_helpers: list[ProjectAssignee] = []   # top-3 помощника
    alien_helper_count: int = 0        # сколько всего помощников


class DashboardProjectsResponse(BaseModel):
    total: int
    done: int
    in_progress: int
    overdue: int
    not_started: int
    total_fact_hours: float
    total_plan_hours: float
    avg_load_pct: float          # total_fact / total_plan * 100
    silent_count: int            # незакрытые проекты: silent_days > 14 или списаний не было (None)
    forecast_done: int
    forecast_pct: float
    projects: list[ProjectItem]
    total_team_fact_hours: float = 0.0     # факт только команды
    total_alien_fact_hours: float = 0.0    # факт помощников извне
    alien_helper_count: int = 0            # уникальных помощников
    alien_projects_count: int = 0          # сколько проектов получили помощь


# ── Widget 2: Norm work plan/fact ────────────────────────────────────────────

class NormWorkTypeBreakdown(BaseModel):
    work_type_id: str
    work_type_code: str | None = None
    label: str
    plan_hours: float
    fact_hours: float
    pct: float


class NormWorkEmployee(BaseModel):
    employee_id: str
    name: str
    initials: str
    plan_hours: float
    fact_hours: float
    pct: float
    foreign_hours: float = 0.0
    foreign_pct: float = 0.0
    work_types: list[NormWorkTypeBreakdown]


class NormWorkRoleGroup(BaseModel):
    role_code: str
    role_label: str
    role_color: str
    employees_count: int
    total_plan: float
    total_fact: float
    total_pct: float
    foreign_hours: float = 0.0
    foreign_pct: float = 0.0
    employees: list[NormWorkEmployee]


class DashboardNormWorkResponse(BaseModel):
    roles: list[NormWorkRoleGroup]
    total_plan: float
    total_fact: float
    total_pct: float
    foreign_hours: float = 0.0
    foreign_pct: float = 0.0


# ── Widget 3: Category metrics ───────────────────────────────────────────────

class CategoryMetaItem(BaseModel):
    key: str
    label: str
    color: str
    hours: float
    worklog_count: int
    issue_count: int
    employee_count: int
    avg_worklog_minutes: float
    pct: float                 # от общего числа часов в периоде


class EmployeeWorklogActivity(BaseModel):
    employee_id: str
    name: str
    initials: str
    last_worklog_at: datetime | None
    days_since_last: int | None    # None если ни одного ворклога
    is_absent: bool                 # сейчас в отсутствии
    absence_label: str | None       # тип отсутствия (отпуск/больничный/...)


class DashboardCategoriesResponse(BaseModel):
    items: list[CategoryMetaItem]
    total_hours: float
    employees: list[EmployeeWorklogActivity]
