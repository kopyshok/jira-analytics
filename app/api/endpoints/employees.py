"""Employees API endpoints.

Список сотрудников для использования во фронтенде (выпадающие списки и т.п.).
"""

from datetime import date, datetime
import uuid
from typing import List, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session, noload, selectinload

from app.core.auth_deps import require_admin
from app.database import get_db
from app.models import Employee, EmployeeAccountAlias, EmployeeTeam, Role, TeamSubgroup
from app.services import subgroup_shares as ss
from app.services.employee_team_service import EmployeeTeamService
from app.services.subgroup_share_service import SubgroupShareService


router = APIRouter()


class EmployeeTeamItem(BaseModel):
    team: str
    is_primary: bool
    joined_at: Optional[date] = None
    left_at: Optional[date] = None
    # Группа внутри команды, если сегодня человек целиком в одной группе;
    # пусто, если у команды выключен признак деления, группы нет или человек
    # поделён между несколькими группами.
    subgroup_id: Optional[str] = None
    # Текущее распределение по группам: «Ломбард 60% · РФМ 40%». Пусто — нет группы.
    subgroup_label: Optional[str] = None

    model_config = {"from_attributes": True}


def _team_items(db: Session, rows: Sequence[EmployeeTeam]) -> List[EmployeeTeamItem]:
    """Строки участия + группа на сегодня из истории распределения."""
    rows = list(rows)
    if not rows:
        return []
    today = date.today()
    records = ss.load_all(db, {r.employee_id for r in rows})
    groups = db.query(TeamSubgroup.id, TeamSubgroup.name, TeamSubgroup.sort_order).all()
    names: dict[str, str] = {g: n for g, n, _ in groups}
    # Порядок групп в подписи — как в реестре (sort_order, имя), тот же,
    # что использует subgroup_shares.distribution_label — экраны согласуются.
    order: dict[str, tuple[int, str]] = {g: (so, n) for g, n, so in groups}
    items: List[EmployeeTeamItem] = []
    for row in rows:
        item = EmployeeTeamItem.model_validate(row)
        rec = ss.record_on(records.get((row.employee_id, row.team), []), today)
        item.subgroup_id = rec.shares[0][0] if rec and len(rec.shares) == 1 else None
        item.subgroup_label = (
            " · ".join(
                f"{names.get(g, '?')}{f' {p}%' if p < 100 else ''}"
                for g, p in sorted(rec.shares, key=lambda gp: order.get(gp[0], (10**9, "")))
            )
            if rec
            else None
        )
        items.append(item)
    return items


class EmployeeResponse(BaseModel):
    id: str
    jira_account_id: str
    display_name: str
    email: Optional[str] = None
    avatar_url: Optional[str] = None
    is_active: bool
    role: Optional[str] = None  # код роли из реестра `roles`
    team: Optional[str] = None  # legacy: имя primary team
    teams: Optional[List[EmployeeTeamItem]] = None  # присутствует только если with_teams=true

    model_config = {"from_attributes": True}


class EmployeePatchRequest(BaseModel):
    """Частичное обновление сотрудника (role, is_active)."""

    role: Optional[str] = None  # None → сбросить роль
    is_active: Optional[bool] = None


class EmployeeFromJiraRequest(BaseModel):
    jira_account_id: str
    jira_username: Optional[str] = None
    display_name: str
    email: Optional[str] = None
    is_active: bool = True
    avatar_url: Optional[str] = None


class RecalcActiveResponse(BaseModel):
    activated: int
    deactivated: int
    total_active: int


@router.get("", response_model=List[EmployeeResponse])
def list_employees(
    is_active: Optional[bool] = Query(None),
    with_teams: bool = Query(False, description="Включить M:N teams в ответ"),
    db: Session = Depends(get_db),
):
    """Список сотрудников."""
    # Участие в командах — одним запросом на всех, а без with_teams не грузим
    # вовсе: иначе сборка ответа читает его по отдельному запросу на человека.
    query = (
        db.query(Employee)
        .options(selectinload(Employee.teams) if with_teams else noload(Employee.teams))
        .order_by(Employee.display_name)
    )
    if is_active is not None:
        query = query.filter(Employee.is_active == is_active)
    employees = query.all()

    result: List[EmployeeResponse] = []
    if with_teams:
        # Строки всех сотрудников за один проход через _team_items — иначе
        # на каждого сотрудника уходит по два лишних запроса.
        rows_by_emp: dict[str, List[EmployeeTeam]] = {
            e.id: sorted(e.teams, key=lambda t: (not t.is_primary, t.team))
            for e in employees
        }
        all_rows: List[EmployeeTeam] = [
            row for rows in rows_by_emp.values() for row in rows
        ]
        all_items = _team_items(db, all_rows)
        items_by_emp: dict[str, List[EmployeeTeamItem]] = {}
        offset = 0
        for emp_id, rows in rows_by_emp.items():
            items_by_emp[emp_id] = all_items[offset : offset + len(rows)]
            offset += len(rows)
        for e in employees:
            payload = EmployeeResponse.model_validate(e)
            payload.teams = items_by_emp[e.id]
            result.append(payload)
    else:
        for e in employees:
            payload = EmployeeResponse.model_validate(e)
            payload.teams = None  # не утекать ORM-relationship когда не запрошено
            result.append(payload)
    return result


@router.post("/from-jira", response_model=EmployeeResponse)
def employee_from_jira(
    req: EmployeeFromJiraRequest,
    db: Session = Depends(get_db),
):
    """Явное добавление сотрудника из Jira (автокомплит на фронте)."""
    alias = (
        db.query(EmployeeAccountAlias)
        .filter(EmployeeAccountAlias.jira_account_id == req.jira_account_id)
        .one_or_none()
    )
    if alias is not None:
        # Учётка слитой карточки: отдаём сотрудника, в которого её влили.
        merged = db.get(Employee, alias.employee_id)
        response = EmployeeResponse.model_validate(merged)
        response.teams = None
        return response
    existing = (
        db.query(Employee)
        .filter(Employee.jira_account_id == req.jira_account_id)
        .one_or_none()
    )
    if existing is None:
        existing = Employee(
            id=str(uuid.uuid4()),
            jira_account_id=req.jira_account_id,
            jira_username=req.jira_username,
            display_name=req.display_name,
            email=req.email,
            avatar_url=req.avatar_url,
            is_active=True,
            synced_at=datetime.utcnow(),
        )
        db.add(existing)
    else:
        existing.display_name = req.display_name
        if req.jira_username:
            existing.jira_username = req.jira_username
        existing.email = req.email
        existing.avatar_url = req.avatar_url
        existing.is_active = True
        existing.synced_at = datetime.utcnow()

    db.flush()
    # Snapshot before commit — commit expires attrs and a subsequent read
    # may hit a thread-rotated connection (see CLAUDE.md ORM caveat).
    response = EmployeeResponse.model_validate(existing)
    response.teams = None  # endpoint does not expose multi-team
    db.commit()
    return response


@router.post("/recalc-active", response_model=RecalcActiveResponse)
def recalc_active(db: Session = Depends(get_db)):
    """Пересчитать is_active для всех сотрудников на основе worklog'ов
    на задачи с категориями «Активный стек» ∪ «Архив квартальных задач»."""
    from app.services.employee_service import EmployeeService

    stats = EmployeeService(db).recalc_active_by_categories()
    return RecalcActiveResponse(
        activated=stats.activated,
        deactivated=stats.deactivated,
        total_active=stats.total_active,
    )


class AutoDetectResponse(BaseModel):
    assigned: int
    skipped: int
    details: List[dict]


@router.post("/auto-detect-teams", response_model=AutoDetectResponse, dependencies=[Depends(require_admin)])
def auto_detect_teams(db: Session = Depends(get_db)):
    """Массово проставить Employee.team по ворклогам (для сотрудников с team=NULL)."""
    summary = EmployeeTeamService(db).auto_detect_all_missing()
    return AutoDetectResponse(
        assigned=summary.assigned,
        skipped=summary.skipped,
        details=summary.details,
    )


# ─── Partial update (role, …) ───


@router.patch("/{employee_id}", response_model=EmployeeResponse)
def patch_employee(
    employee_id: str,
    req: EmployeePatchRequest,
    db: Session = Depends(get_db),
):
    """Частично обновить поля сотрудника: `role`, `is_active`."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")

    data = req.model_dump(exclude_unset=True)
    if "role" in data:
        role = data["role"]
        if role is not None:
            valid_codes = {
                r.code for r in db.query(Role).filter(Role.is_active.is_(True)).all()
            }
            if role not in valid_codes:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown role {role!r}. Allowed: {sorted(valid_codes)}",
                )
        emp.role = role
    if "is_active" in data and data["is_active"] is not None:
        emp.is_active = data["is_active"]

    # Snapshot before commit — see CLAUDE.md ORM caveat.
    response = EmployeeResponse.model_validate(emp)
    response.teams = None
    db.commit()
    return response


# ─── Legacy single-team endpoint (deprecated, kept for compat) ───

class TeamUpdateRequest(BaseModel):
    team: Optional[str] = None


@router.put(
    "/{employee_id}/team",
    response_model=EmployeeResponse,
    deprecated=True,
    description="Deprecated — используйте /teams endpoints для multi-team",
)
def set_team_legacy(
    employee_id: str,
    req: TeamUpdateRequest,
    db: Session = Depends(get_db),
):
    """Заменяет все membership одной командой и делает её primary.
    Пустое значение = очистить все membership."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    svc = EmployeeTeamService(db)
    if req.team:
        svc.replace_teams(employee_id, [req.team], primary=req.team)
    else:
        svc.replace_teams(employee_id, [])
    db.refresh(emp)
    response = EmployeeResponse.model_validate(emp)
    response.teams = None  # legacy endpoint does not expose multi-team
    return response


# ─── New M:N team endpoints ───

class AddTeamRequest(BaseModel):
    team: str
    is_primary: bool = False
    joined_at: Optional[date] = None


class ReplaceTeamsRequest(BaseModel):
    teams: List[str]
    primary: Optional[str] = None


class SetPrimaryRequest(BaseModel):
    team: str


@router.get("/{employee_id}/teams", response_model=List[EmployeeTeamItem])
def get_teams(employee_id: str, db: Session = Depends(get_db)):
    """Список команд сотрудника."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    rows = EmployeeTeamService(db).list_teams(employee_id)
    return _team_items(db, rows)


@router.post("/{employee_id}/teams", response_model=EmployeeTeamItem)
def post_team(
    employee_id: str,
    req: AddTeamRequest,
    db: Session = Depends(get_db),
):
    """Добавить команду сотруднику."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    try:
        row = EmployeeTeamService(db).add_team(
            employee_id, req.team, is_primary=req.is_primary, joined_at=req.joined_at,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _team_items(db, [row])[0]


@router.put("/{employee_id}/teams/primary", response_model=List[EmployeeTeamItem])
def put_primary(
    employee_id: str,
    req: SetPrimaryRequest,
    db: Session = Depends(get_db),
):
    """Сменить primary-команду сотрудника."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    svc = EmployeeTeamService(db)
    try:
        svc.set_primary(employee_id, req.team)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Employee not in team {req.team!r}")
    rows = svc.list_teams(employee_id)
    return _team_items(db, rows)


@router.put("/{employee_id}/teams", response_model=List[EmployeeTeamItem])
def put_teams(
    employee_id: str,
    req: ReplaceTeamsRequest,
    db: Session = Depends(get_db),
):
    """Заменить весь набор команд сотрудника."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    rows = EmployeeTeamService(db).replace_teams(
        employee_id, req.teams, primary=req.primary,
    )
    return _team_items(db, rows)


@router.delete("/{employee_id}/teams/{team}", status_code=204)
def delete_team(
    employee_id: str,
    team: str,
    db: Session = Depends(get_db),
):
    """Удалить команду у сотрудника."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    EmployeeTeamService(db).remove_team(employee_id, team)
    return Response(status_code=204)


class JoinedAtPayload(BaseModel):
    joined_at: Optional[date] = None


@router.patch("/{employee_id}/teams/{team}/joined-at", response_model=EmployeeTeamItem)
def patch_joined_at(
    employee_id: str,
    team: str,
    payload: JoinedAtPayload,
    db: Session = Depends(get_db),
):
    """Установить дату вступления сотрудника в команду."""
    try:
        row = EmployeeTeamService(db).set_joined_at(employee_id, team, payload.joined_at)
    except ValueError as e:
        msg = str(e)
        if "not found" in msg:
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=422, detail=msg)
    return _team_items(db, [row])[0]


class LeftAtPayload(BaseModel):
    left_at: Optional[date] = None


@router.patch("/{employee_id}/teams/{team}/left-at", response_model=EmployeeTeamItem)
def patch_left_at(
    employee_id: str,
    team: str,
    payload: LeftAtPayload,
    db: Session = Depends(get_db),
):
    """Установить дату выбытия сотрудника из команды."""
    try:
        row = EmployeeTeamService(db).set_left_at(employee_id, team, payload.left_at)
    except ValueError as e:
        msg = str(e)
        if "not found" in msg:
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=422, detail=msg)
    return _team_items(db, [row])[0]


class TransferRequest(BaseModel):
    from_team: str
    to_team: str
    on: date
    # Обязательна, если у новой команды есть деление на группы.
    subgroup_id: Optional[str] = None


@router.post("/{employee_id}/teams/transfer", response_model=List[EmployeeTeamItem])
def post_transfer(
    employee_id: str,
    req: TransferRequest,
    db: Session = Depends(get_db),
):
    """Перевести сотрудника в другую команду с указанной даты."""
    emp = db.query(Employee).filter(Employee.id == employee_id).one_or_none()
    if emp is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    groups = dict(ss.team_subgroups(db, req.to_team))
    if groups and req.subgroup_id not in groups:
        raise HTTPException(status_code=422, detail="Выберите группу в новой команде")
    svc = EmployeeTeamService(db)
    try:
        svc.transfer(employee_id, from_team=req.from_team, to_team=req.to_team, on=req.on)
    except ValueError as e:
        msg = str(e)
        if "не найдено" in msg:
            raise HTTPException(status_code=404, detail=msg)
        raise HTTPException(status_code=422, detail=msg)
    if groups and req.subgroup_id:
        SubgroupShareService(db).set_record(
            employee_id, req.to_team, req.on, {req.subgroup_id: 100}
        )
    rows = svc.list_teams(employee_id)
    return _team_items(db, rows)
