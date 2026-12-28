"""Issue model - represents Jira issues/tasks."""

from typing import Optional, List, TYPE_CHECKING

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, String, Text, false, true
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import SyncedMixin, generate_uuid
from app.database import Base

if TYPE_CHECKING:
    from app.models.project import Project
    from app.models.worklog import Worklog
    from app.models.comment import Comment

# JSON задачи. На PostgreSQL — JSONB: у простого json нет оператора равенства,
# и SELECT DISTINCT по строкам задач падает. None пишется как SQL NULL,
# а не как JSON-строка 'null', чтобы «IS NULL» находил пустые значения.
_ISSUE_JSON = JSON(none_as_null=True).with_variant(
    postgresql.JSONB(none_as_null=True), "postgresql"
)


class Issue(Base, SyncedMixin):
    """Jira issue model.
    
    Represents tasks, bugs, stories, epics, and subtasks.
    Supports parent-child hierarchy (epics -> stories -> subtasks).
    """

    __tablename__ = "issues"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=generate_uuid
    )
    jira_issue_id: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    key: Mapped[str] = mapped_column(
        String(32), unique=True, index=True, nullable=False
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    issue_type: Mapped[str] = mapped_column(String(50), nullable=False)  # Task, Bug, Story, Epic
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    # Jira statusCategory.key: 'new' | 'indeterminate' | 'done' (nullable for
    # older installs). Нужна чтобы красить бейджи в то же, что показывает Jira.
    status_category: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    priority: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # KPI: резолюция Jira («Готово» / «Отменено» / ...) и дата резолюции —
    # отдельно от статуса, чтобы отличить фактически выполненные задачи от
    # отменённых (у обоих status_category='done').
    resolution: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)

    # KPI: поля, приходящие из Jira по сопоставлению в настройках
    environment: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    subtype: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    cost_type: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, index=True)
    cycle_time_fact: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Сколько дней задача простояла в статусах паузы («Приостановлено»).
    # Считается из истории статусов Jira, вычитается из факта Cycle Time.
    paused_days: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    direction: Mapped[Optional[str]] = mapped_column(String(200), nullable=True, index=True)

    # Рабочий стол тимлида: спринт и релиз задачи.
    # sprint — последний спринт (активный, иначе самый поздний по дате начала),
    # sprints — все спринты задачи в хронологическом порядке (JSON-список имён),
    # release — версия исправления из Jira (fixVersions).
    sprint: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    sprints: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    release: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)

    # Foreign keys
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id"), nullable=False, index=True
    )
    parent_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("issues.id"), nullable=True, index=True
    )
    
    # Analytics fields (populated during mapping phase)
    category: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)  # development, testing, management, etc.
    estimated_hours: Mapped[Optional[float]] = mapped_column(nullable=True)

    # User-configurable fields
    team: Mapped[Optional[str]] = mapped_column(String(200), nullable=True, index=True)
    participating_teams: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Jira custom «Цели» (customfield_11421 by default) — напр. «3кв25».
    # Тянется через AppSetting.jira_goals_field_id, сохраняется плоской
    # строкой (comma-joined для multi-select).
    goals: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Кастомные текстовые поля Jira: «Цель задачи», «Описание текущего поведения».
    # IDs настраиваются через AppSetting (`jira_goal_field_id`, `jira_current_behavior_field_id`).
    goal_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    current_behavior: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Planned effort (from Jira «Плановые трудозатраты» tab — RFA/ITL)
    # _jira — значение из Jira (пишет sync); _manual — ручной override через UI.
    # property planned_<role>_hours: manual ?? jira (backward-compat для читателей).
    planned_analyst_hours_jira: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_analyst_hours_manual: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_dev_hours_jira: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_dev_hours_manual: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_qa_hours_jira: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_qa_hours_manual: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_opo_hours_jira: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    planned_opo_hours_manual: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Несколько полей оценки на роль (см. app/services/plan_sources.py).
    # planned_hours_sources — кандидаты из Jira на момент синка:
    #   {role: [{"source": field_id|"sum", "label": str, "value": float}]}.
    # planned_hours_choice — выбор пользователя при споре:
    #   {role: {"source": field_id|"sum"|"manual", "fingerprint": str}};
    #   действует, пока отпечаток текущих кандидатов совпадает.
    # Действующее значение по-прежнему лежит в planned_<role>_hours_jira.
    planned_hours_sources: Mapped[Optional[dict]] = mapped_column(_ISSUE_JSON, nullable=True)
    planned_hours_choice: Mapped[Optional[dict]] = mapped_column(_ISSUE_JSON, nullable=True)

    @property
    def planned_analyst_hours(self) -> Optional[float]:
        """Ручной override имеет приоритет над значением из Jira."""
        return self.planned_analyst_hours_manual if self.planned_analyst_hours_manual is not None else self.planned_analyst_hours_jira

    @property
    def planned_dev_hours(self) -> Optional[float]:
        """Ручной override имеет приоритет над значением из Jira."""
        return self.planned_dev_hours_manual if self.planned_dev_hours_manual is not None else self.planned_dev_hours_jira

    @property
    def planned_qa_hours(self) -> Optional[float]:
        """Ручной override имеет приоритет над значением из Jira."""
        return self.planned_qa_hours_manual if self.planned_qa_hours_manual is not None else self.planned_qa_hours_jira

    @property
    def planned_opo_hours(self) -> Optional[float]:
        """Ручной override имеет приоритет над значением из Jira."""
        return self.planned_opo_hours_manual if self.planned_opo_hours_manual is not None else self.planned_opo_hours_jira

    @property
    def is_done(self) -> bool:
        """Задача выполнена: категория статуса Jira «done».

        Имя статуса не годится — у нас «ГОТОВО», «Готово», «Won't Do», и Jira
        переименовывает их. Имя «Done» оставлено для данных без категории.
        """
        return self.status_category == "done" or (self.status or "").lower() == "done"

    # Phase durations (days) — synced from Jira.
    duration_analyst_days: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    duration_dev_days: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    duration_qa_days: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    duration_launch_days: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Prioritization signals (normalized to low | medium | high).
    impact: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    risk: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    # Группа внутри команды. Разрешается лесенкой в SubgroupResolver:
    # assigned_subgroup_id -> группа ближайшего предка -> группа исполнителя.
    assigned_subgroup_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("team_subgroups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    subgroup_verified: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # Результат лесенки, материализованный: витрины считают агрегаты в SQL и
    # не могут ходить вверх по родителям для каждой задачи. Пересчитывается
    # там же, где пересчитываются категории (см. SubgroupResolver).
    effective_subgroup_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("team_subgroups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    auto_stage: Mapped[Optional[str]] = mapped_column(String(16))
    manual_stage: Mapped[Optional[str]] = mapped_column(String(16))
    assigned_category: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    category_verified: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    require_child_verification: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Переезд задачи к другому родителю со сменой наследуемой категории.
    # parent_changed — пометка «сменился родитель» (значок + фильтр в стопке).
    # category_context — категория от родителя, зафиксированная на момент
    #   последнего подтверждения (точка отсчёта + значение «была» в подсказке).
    # category_context_key — ключ родителя-источника на тот же момент («из X»).
    parent_changed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False, index=True,
    )
    category_context: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    category_context_key: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    include_in_analysis: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true(), nullable=True)
    # Задача попала в БД только через worklog автора (Bucket B) — не входит в
    # основной scope проекта. Используется для фильтрации в аналитике.
    out_of_scope: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False, index=True,
    )

    # Jira assignee display name (denormalized from Jira, read-only).
    assignee_display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Jira assignee/creator как личности (ключ пользователя Jira) + имя автора. Нужны для
    # плитки «Залежавшиеся задачи» на рабочем столе (автор=аналитик / исполнитель=аналитик).
    assignee_account_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    reporter_account_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    reporter_display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Рабочий стол тимлида: кастомное поле Jira «Разработчик» (тип user) и
    # «DEV est (ч)» — оценка разработки конкретной задачи. Не путать с
    # planned_dev_hours: та приходит с вкладки плановых трудозатрат RFA/эпика.
    developer_account_id: Mapped[Optional[str]] = mapped_column(
        String(128), nullable=True, index=True
    )
    developer_display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    dev_est_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Заказчик из карточки Jira (настройка ``jira_customer_field_id``), пишет
    # только синк. Строка бэклога показывает его, пока заказчика не выбрали вручную.
    customer_display_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Финансовые поля карточки проекта (``app/services/finance_fields.py``), пишет только синк.
    finance_analysis_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    finance_dev_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    finance_effect_year: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    finance_saving_year: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    finance_expected_effect: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    finance_payback_years: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Jira metadata for triage (e.g. «какие Done висят давно — в архив»)
    status_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    # Jira `updated` — дата последнего изменения задачи (любое касание).
    jira_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    # KPI: дата создания задачи в Jira (не путать с created_at — датой вставки
    # строки в нашу базу). Нужна метрикам, отбирающим «создана и закрыта в периоде».
    jira_created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    due_date: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Customer ratings (Jira custom fields, 1-5 шкала)
    rating_quality: Mapped[Optional[int]] = mapped_column(nullable=True)
    rating_speed: Mapped[Optional[int]] = mapped_column(nullable=True)
    rating_result: Mapped[Optional[int]] = mapped_column(nullable=True)

    # Plan dates (зарезервированы под будущий инструмент планирования)
    planned_start_date: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    planned_end_date: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Relationships
    project: Mapped["Project"] = relationship(back_populates="issues")
    parent: Mapped[Optional["Issue"]] = relationship(
        "Issue",
        remote_side=[id],
        backref="children",
    )
    worklogs: Mapped[List["Worklog"]] = relationship(back_populates="issue")
    comments: Mapped[List["Comment"]] = relationship(back_populates="issue")

    def __repr__(self) -> str:
        return f"<Issue {self.key}: {self.summary[:30]}>"
