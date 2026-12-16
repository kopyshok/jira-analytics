"""Чтение Excel без сохранения файла и проверка отпусков перед записью."""
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import re
from typing import Literal
from zipfile import ZipFile

from openpyxl import load_workbook
from pydantic import BaseModel, Field
from sqlalchemy import false, select, update
from sqlalchemy.orm import Session

from app.models import Absence, AbsenceReason, Employee, EmployeeTeam
from app.models.app_setting import AppSetting
from app.services.team_membership import member_intervals

MAX_BYTES = 5 * 1024 * 1024


class Mapping(BaseModel):
    header: int = Field(ge=0, lt=5000)
    person: int = Field(ge=0, lt=400)
    mode: Literal["list", "calendar"]
    start: int | None = Field(default=None, ge=0, lt=400)
    end: int | None = Field(default=None, ge=0, lt=400)
    marker: str | None = Field(default=None, max_length=32)


class Period(BaseModel):
    employee_id: str = Field(min_length=1, max_length=36)
    start_date: date
    end_date: date


class ImportRequest(BaseModel):
    team: str = Field(min_length=1, max_length=100)
    reason_id: str
    rows: list[Period] = Field(min_length=1, max_length=1000)
    signature: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    mapping: Mapping | None = None


def template_key(user_id: str, team: str, signature: str) -> str:
    """Схема конкретного пользователя, команды и структуры листа."""
    data = json.dumps([user_id, team, signature]).encode()
    return "absence_template_" + sha256(data).hexdigest()


class SheetLimit(ValueError):
    pass


def read_book(data: bytes) -> list[dict]:
    """Даты приводим к ISO. Координаты цветов и номера столбцов начинаются с нуля."""
    source = BytesIO(data)
    with ZipFile(source) as archive:
        if len(archive.infolist()) > 1000 or sum(f.file_size for f in archive.infolist()) > 32 * 1024**2:
            raise SheetLimit("Слишком большая книга. Оставьте только листы с отпусками.")
        # Некоторые выгрузки указывают sharedStrings.xml в описании книги,
        # но в архиве называют его SharedStrings.xml. Исправляем только копию в памяти.
        strings = "xl/sharedStrings.xml"
        names = archive.namelist()
        if (strings not in names and "xl/SharedStrings.xml" in names
                and b"/xl/sharedStrings.xml" in archive.read("[Content_Types].xml")):
            source = BytesIO()
            with ZipFile(source, "w") as normalized:
                for part in archive.infolist():
                    name = strings if part.filename == "xl/SharedStrings.xml" else part.filename
                    normalized.writestr(name, archive.read(part))
    book = load_workbook(source, read_only=True, data_only=True, keep_links=False)
    sheets = []
    remaining = 200_000
    text_budget = 4_000_000
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            rows: list[list[str]] = []
            colors = {}
            sheet.reset_dimensions()
            for r, cells in enumerate(sheet.iter_rows()):
                remaining -= len(cells)
                if r >= 5000 or len(cells) > 400 or remaining < 0:
                    raise SheetLimit("Лимит книги — 200 000 ячеек, листа — 5 000 строк и 400 столбцов.")
                row = []
                for col, cell in enumerate(cells):
                    value = cell.value
                    text = value.strftime("%Y-%m-%d") if isinstance(value, date) else (
                        "" if value is None else str(value).strip()
                    )
                    text_budget -= len(text)
                    if text_budget < 0:
                        raise SheetLimit("Слишком много текста. Оставьте только таблицу отпусков.")
                    row.append(text)
                    fill = cell.fill
                    if fill and fill.patternType == "solid":
                        color = fill.fgColor
                        colors[f"{r}:{col}"] = (
                            "#" + color.rgb[-6:] if color.type == "rgb"
                            else f"{color.type}-{color.value}-{color.tint:g}"
                        )
                rows.append(row)
            if not any(any(row) for row in rows):
                continue
            first = next((i for i, row in enumerate(rows) if sum(map(bool, row)) >= 2), 0)
            header = next((
                i for i, row in enumerate(rows[:50])
                if sum(map(bool, row)) >= 2 and any(
                    v.lower().replace(".", "") in {"фио", "сотрудник", "фамилия", "employee", "name"}
                    for v in row
                )
            ), first)
            labels = [
                "<date>" if re.fullmatch(r"\d{4}-\d\d-\d\d|\d{1,2}[./-]\d{1,2}[./-]\d{4}", v)
                else v.lower() for v in rows[header]
            ]
            labels.insert(0, str(header))
            signature = sha256(json.dumps(labels, ensure_ascii=False).encode()).hexdigest()
            sheets.append(dict(name=sheet.title, rows=rows, colors=colors,
                               header=header, signature=signature))
    finally:
        book.close()
    if not sheets:
        raise SheetLimit("Нет видимых листов с данными.")
    return sheets


class Conflict(ValueError):
    pass


def save_periods(db: Session, user_id: str, data: ImportRequest) -> None:
    """Проверяем весь пакет под блокировкой, сохраняем одной транзакцией."""
    ids = sorted({row.employee_id for row in data.rows})
    if db.get_bind().dialect.name == "sqlite":
        # SQLite не поддерживает FOR UPDATE. До чтения занять запись без изменения данных.
        db.execute(update(EmployeeTeam).where(false()).values(team=EmployeeTeam.team))
    active = set(db.scalars(
        select(Employee.id).where(Employee.id.in_(ids), Employee.is_active.is_(True))
        .order_by(Employee.id).with_for_update()
    ))
    reason = db.get(AbsenceReason, data.reason_id)
    if not reason or not reason.is_active or not reason.is_planned:
        raise ValueError("Выберите действующую причину планового отсутствия.")
    start = min(row.start_date for row in data.rows)
    end = max(row.end_date for row in data.rows)
    intervals = member_intervals(db, [data.team], start, end)
    existing = db.query(Absence).filter(
        Absence.employee_id.in_(ids), Absence.start_date <= end, Absence.end_date >= start,
    ).all()
    periods: dict[str, list[tuple[date, date]]] = {key: [] for key in ids}
    for item in existing:
        periods[item.employee_id].append((item.start_date, item.end_date))
    for index, row in enumerate(data.rows, 1):
        key = row.employee_id
        a, b = row.start_date, row.end_date
        if b < a:
            raise ValueError(f"Запись {index}. Конец раньше начала.")
        if key not in active or not any(lo <= a and b <= hi for lo, hi in intervals.get(key, [])):
            raise ValueError(f"Запись {index}. Сотрудник вне команды в указанный период.")
        if any(lo <= b and hi >= a for lo, hi in periods[key]):
            raise Conflict(f"Запись {index}. Есть пересечение. Обновите список отсутствий.")
        periods[key].append((a, b))
    if data.signature and data.mapping:
        key = template_key(user_id, data.team, data.signature)
        template = db.query(AppSetting).filter_by(key=key).one_or_none()
        if template is None:
            template = AppSetting(key=key)
            db.add(template)
        template.value = data.mapping.model_dump_json()
    db.add_all(Absence(reason_id=data.reason_id, **row.model_dump()) for row in data.rows)
    db.commit()
