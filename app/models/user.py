import json
from enum import Enum as PyEnum

from sqlalchemy import Boolean, Enum, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.base import TimestampMixin, generate_uuid


class UserRole(str, PyEnum):
    admin = "admin"
    super_manager = "super_manager"
    manager = "manager"
    # Вошёл через корпоративный аккаунт, роль ещё не назначена: видит только
    # окно «Доступ закрыт». Длина колонки (13) вмещает значение без миграции.
    no_access = "no_access"


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=generate_uuid
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, native_enum=False), nullable=False
    )
    default_team: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    selected_teams_raw: Mapped[str] = mapped_column(
        "selected_teams", Text, nullable=False, default="[]"
    )
    selected_subgroups_raw: Mapped[str] = mapped_column(
        "selected_subgroups", Text, nullable=False, default="[]", server_default="[]"
    )
    selected_period_raw: Mapped[str] = mapped_column(
        "selected_period", Text, nullable=False, default="{}"
    )
    analytics_columns_raw: Mapped[str] = mapped_column(
        "analytics_columns", Text, nullable=False, default="[]"
    )
    analytics_layout_raw: Mapped[str] = mapped_column(
        "analytics_layout", Text, nullable=False, default="{}", server_default="{}"
    )
    selected_theme: Mapped[str] = mapped_column(
        String(20), nullable=False, default="aurora-dark", server_default="aurora-dark"
    )
    appearance_settings_raw: Mapped[str] = mapped_column(
        "appearance_settings", Text, nullable=False, default="{}", server_default="{}"
    )
    last_seen_release_version: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    team_desk_filter_raw: Mapped[str] = mapped_column(
        "team_desk_filter", Text, nullable=False, default="{}", server_default="{}"
    )
    onboarding_raw: Mapped[str] = mapped_column(
        "onboarding", Text, nullable=False, default="{}", server_default="{}"
    )

    @property
    def selected_teams(self) -> list[str]:
        try:
            return json.loads(self.selected_teams_raw or "[]")
        except (TypeError, ValueError):
            return []

    @selected_teams.setter
    def selected_teams(self, value: list[str]) -> None:
        self.selected_teams_raw = json.dumps(list(value or []))

    @property
    def selected_subgroups(self) -> list[str]:
        try:
            return json.loads(self.selected_subgroups_raw or "[]")
        except (TypeError, ValueError):
            return []

    @selected_subgroups.setter
    def selected_subgroups(self, value: list[str]) -> None:
        self.selected_subgroups_raw = json.dumps(list(value or []))

    @property
    def selected_period(self) -> dict:
        try:
            return json.loads(self.selected_period_raw or "{}")
        except (TypeError, ValueError):
            return {}

    @selected_period.setter
    def selected_period(self, value: dict) -> None:
        self.selected_period_raw = json.dumps(value or {})

    @property
    def analytics_columns(self) -> list[str]:
        try:
            return json.loads(self.analytics_columns_raw or "[]")
        except (TypeError, ValueError):
            return []

    @analytics_columns.setter
    def analytics_columns(self, value: list[str]) -> None:
        self.analytics_columns_raw = json.dumps(list(value or []))

    @property
    def analytics_layout(self) -> dict:
        try:
            return json.loads(self.analytics_layout_raw or "{}")
        except (TypeError, ValueError):
            return {}

    @analytics_layout.setter
    def analytics_layout(self, value: dict) -> None:
        self.analytics_layout_raw = json.dumps(value or {})

    @property
    def appearance_settings(self) -> dict:
        try:
            return json.loads(self.appearance_settings_raw or "{}")
        except (TypeError, ValueError):
            return {}

    @appearance_settings.setter
    def appearance_settings(self, value: dict) -> None:
        self.appearance_settings_raw = json.dumps(value or {})

    @property
    def team_desk_filter(self) -> dict:
        try:
            return json.loads(self.team_desk_filter_raw or "{}")
        except (TypeError, ValueError):
            return {}

    @team_desk_filter.setter
    def team_desk_filter(self, value: dict) -> None:
        self.team_desk_filter_raw = json.dumps(value or {}, ensure_ascii=False)

    @property
    def onboarding(self) -> dict:
        try:
            return json.loads(self.onboarding_raw or "{}")
        except (TypeError, ValueError):
            return {}

    @onboarding.setter
    def onboarding(self, value: dict) -> None:
        self.onboarding_raw = json.dumps(value or {}, ensure_ascii=False)
