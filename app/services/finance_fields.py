"""Финансовые поля карточки проекта в Jira.

Набор полей известен заранее. Поле включено, когда в настройках выбрано
соответствующее поле Jira; пустая настройка — колонки нет ни в сценарии, ни
в выгрузке. Значения пишет только синхронизация.
"""
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import Session

from app.models import AppSetting, Issue


@dataclass(frozen=True)
class FinanceField:
    key: str  # колонка задачи и ключ в ответах API
    label: str
    summable: bool = True

    @property
    def setting(self) -> str:
        return f"jira_{self.key}_field_id"


FINANCE_FIELDS = (
    FinanceField("finance_analysis_cost", "Стоимость анализа"),
    FinanceField("finance_dev_cost", "Стоимость разработки"),
    FinanceField("finance_effect_year", "Экономический эффект, год"),
    FinanceField("finance_saving_year", "Экономия в год"),
    FinanceField("finance_expected_effect", "Ожидаемый эффект за год"),
    # Срок по строкам не складывается.
    FinanceField("finance_payback_years", "Окупаемость проекта, год", summable=False),
)
BY_SETTING = {f.setting: f for f in FINANCE_FIELDS}


def enabled_fields(db: Session) -> list[FinanceField]:
    """Поля, для которых в настройках выбрано поле Jira, в порядке показа."""
    rows = db.query(AppSetting.key, AppSetting.value).filter(AppSetting.key.in_(BY_SETTING))
    on = {key for key, value in rows if value and value.strip()}
    return [f for f in FINANCE_FIELDS if f.setting in on]


def finance_values(issue: Optional[Issue]) -> dict[str, float]:
    """Заполненные суммы карточки. Значение своё: от парного проекта не переносится."""
    if issue is None:
        return {}
    return {f.key: v for f in FINANCE_FIELDS if (v := getattr(issue, f.key)) is not None}
