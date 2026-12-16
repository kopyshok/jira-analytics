"""Разовая доработка данных: категория инициативы доходит до вложенных задач.

До версии 1.17 назначение категории родителю не меняло сохранённую категорию
его потомков, и их часы оставались в «Незаполненных». Новые назначения уже
доходят сами, а прежние нужно один раз догнать.

Берём только задачи без своей категории, которые числятся незаполненными:
часы, уже отнесённые к другим категориям, в прошлых отчётах не сдвигаются.
Пометки «переехала к другому родителю» не ставим — родитель у задач прежний.

Выполняется в фоне планировщиком после запуска сервиса. Признак выполнения
хранится в настройках приложения и ставится только в конце, поэтому прерванная
перезапуском или упавшая работа повторится. Повтор безопасен: второй проход
не находит что менять. После обновления всех окружений модуль можно удалить
вместе с вызовом из ``app.main``.
"""
import logging
from datetime import datetime
from typing import Callable, Optional

from app.database import SessionLocal
from app.models.app_setting import AppSetting
from app.models.issue import Issue
from app.services.categories import UNFILLED_WORKLOG_CODE
from app.services.category_resolver import CategoryResolver
from app.services.mapping_service import MappingService

logger = logging.getLogger(__name__)

FLAG_KEY = "refresh_inherited_categories_done"


def refresh_inherited_categories_once(_session_factory: Optional[Callable] = None) -> int:
    """Догнать категории вложенных задач. Возвращает число исправленных задач."""
    db = (_session_factory or SessionLocal)()
    try:
        if db.query(AppSetting).filter_by(key=FLAG_KEY).first() is not None:
            return 0

        resolver = CategoryResolver(db)
        # Загружаем все задачи сразу: цепочки родителей берутся из памяти, без запроса на каждую.
        issues = db.query(Issue).all()
        stale = [
            issue.id
            for issue in issues
            if not issue.assigned_category
            and issue.category in (None, "", UNFILLED_WORKLOG_CODE)
            and resolver.resolve_for_issue(issue).category_code != UNFILLED_WORKLOG_CODE
        ]
        # Перечитываем найденные заново: за время отбора категорию могли поменять.
        del issues
        db.expire_all()
        changed = MappingService(db).recalculate_for_issues(stale)
        db.add(AppSetting(key=FLAG_KEY, value=datetime.utcnow().isoformat(timespec="seconds")))
        db.commit()
        logger.info("refresh_inherited_categories: готово, исправлено задач %d", changed)
        return changed
    except Exception:
        db.rollback()
        logger.exception("refresh_inherited_categories: не удалось, повтор через час")
        return 0
    finally:
        db.close()
