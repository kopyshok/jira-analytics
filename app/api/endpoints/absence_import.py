"""Импорт плановых отсутствий. Чтение и подбор столбцов не меняют данные."""
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.ai_deps import require_ai_enabled
from app.core.auth_deps import get_current_user
from app.database import get_db
from app.models.app_setting import AppSetting
from app.models.user import User
from app.services.absence_import import (
    MAX_BYTES, Conflict, ImportRequest, SheetLimit, read_book, save_periods, template_key,
)
from app.services.event_bus import EventBroadcaster, get_event_bus
from app.services.llm.base import get_llm_provider
from app.services.quarter_results import require_team

router = APIRouter(prefix="/absences/import")


def _scan(data: bytes, db: Session, user: User, team: str) -> list[dict]:
    try:
        sheets = read_book(data)
    except SheetLimit as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(422, "Не удалось прочитать книгу. Откройте её в Excel и сохраните копию в формате .xlsx.") from exc
    keys = [template_key(user.id, team, sheet["signature"]) for sheet in sheets]
    saved = dict(db.query(AppSetting.key, AppSetting.value).filter(AppSetting.key.in_(keys)).all())
    for key, sheet in zip(keys, sheets):
        sheet["mapping"] = json.loads(saved[key]) if key in saved else None
        if sheet["mapping"] and sheet["mapping"]["header"] >= len(sheet["rows"]):
            sheet["mapping"] = None
    return sheets


@router.post("/scan")
async def scan(
    request: Request, team: str = Query(min_length=1, max_length=100),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """Файл принимается в памяти без временной копии на диске."""
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Максимальный размер файла — 5 МБ.")
        data.extend(chunk)
    return await run_in_threadpool(_scan, bytes(data), db, user, team)


class Column(BaseModel):
    label: str = Field(max_length=100)
    dates: int = Field(ge=0, le=20)
    names: int = Field(ge=0, le=20)
    texts: int = Field(ge=0, le=20)


class Suggestion(BaseModel):
    person: int = Field(ge=0, strict=True)
    start: int = Field(ge=0, strict=True)
    end: int = Field(ge=0, strict=True)


# Передаём только известные слова заголовков и счётчики типов значений.
WORDS = set(("фио фамилия имя отчество работник сотрудник специалист отпуск период дата даты "
             "ухода выхода начало окончания конец завершение первый последний день с по до от "
             "нач план факт плановый фактический возврат включительно на работу табельный номер "
             "name employee start end date from to").split())


@router.post("/suggest", dependencies=[Depends(require_ai_enabled)])
async def suggest(columns: list[Column], db: Session = Depends(get_db)) -> Suggestion:
    """ИИ предлагает только номера столбцов и не получает строки файла."""
    if not 3 <= len(columns) <= 100:
        raise HTTPException(422, "Для подсказки укажите от 3 до 100 столбцов.")
    stats = [
        dict(index=i, words=[w for w in c.label.lower().split() if w in WORDS],
             dates=c.dates, names=c.names, texts=c.texts)
        for i, c in enumerate(columns)
    ]
    prompt = (
        "В таблице отпусков выбери индексы ФИО (person), начала (start) и последнего дня "
        "отпуска включительно (end). Не используй дату выхода на работу. Если неясно, верни -1. "
        "names — число совпадений с командой, dates — число дат. Ответ JSON с целыми значениями. "
        + json.dumps(stats, ensure_ascii=False)
    )
    schema = {"type": "object", "required": ["person", "start", "end"],
              "properties": {k: {"type": "integer"} for k in ("person", "start", "end")}}
    try:
        provider = await run_in_threadpool(get_llm_provider, db)
        result, _ = await provider.structured_json(prompt, schema)
        picked = Suggestion.model_validate(result)
        indices = {picked.person, picked.start, picked.end}
        if len(indices) != 3 or max(indices) >= len(columns):
            raise ValueError
        return picked
    except Exception as exc:
        raise HTTPException(422, "ИИ не смог определить столбцы. Выберите их вручную.") from exc


@router.post("", status_code=201)
def confirm(
    data: ImportRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Создать подтверждённые периоды и обновить ресурс у всех пользователей."""
    require_team(user, data.team)
    try:
        save_periods(db, user.id, data)
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["capacity"]})
    return {"created": len(data.rows)}
