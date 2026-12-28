"""Teams API endpoint.

Плоский список команд (`GET /teams`) — быстрый источник для глобального
фильтра в шапке, собирается из `Issue.team` и `EmployeeTeam.team`.

Реестр (`GET /teams/registry`) добавляет к именам настройки: признак деления
на группы и сами группы. Имя команды остаётся ключом — строковые поля в
задачах, участии сотрудников, сценариях и планах не меняются.
"""

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, selectinload

from app.core.auth_deps import require_admin
from app.database import get_db
from app.models import Employee, EmployeeTeam, Team
from app.schemas.team import (
    EmployeeSubgroupIn,
    SubgroupIn,
    SubgroupOut,
    SubgroupShareItem,
    SubgroupShareRecordIn,
    SubgroupShareRecordOut,
    TeamOut,
    TeamPatch,
    UngroupedEmployeeOut,
)
from app.services import subgroup_shares as ss
from app.services.plan_common import quarter_bounds
from app.services.subgroup_share_service import SubgroupShareService
from app.services.team_registry_service import TeamRegistryService, issue_team_names


router = APIRouter()

# Правка реестра команд и групп — административная операция: экран живёт
# в разделе администратора, а удаление группы снимает её с сотрудников и задач.
_admin_only = [Depends(require_admin)]


@router.get("", response_model=List[str])
def list_teams(db: Session = Depends(get_db)) -> List[str]:
    """Уникальные имена команд из локальной БД (issues + employee memberships)."""
    merged = set(issue_team_names(db))
    merged.update(value for (value,) in db.query(EmployeeTeam.team).distinct())
    return sorted(v for v in merged if v)


def _to_out(team: Team) -> TeamOut:
    return TeamOut(
        name=team.name,
        has_subgroups=team.has_subgroups,
        counts_qa=team.counts_qa,
        subgroups=[SubgroupOut.model_validate(g) for g in team.subgroups],
    )


@router.get("/registry", response_model=List[TeamOut])
def list_registry(db: Session = Depends(get_db)) -> List[TeamOut]:
    """Реестр команд. Перед выдачей подтягивает имена, появившиеся в данных."""
    TeamRegistryService(db).sync_names()
    teams = db.query(Team).options(selectinload(Team.subgroups)).order_by(Team.name).all()
    return [_to_out(t) for t in teams]


@router.get("/ungrouped", response_model=List[UngroupedEmployeeOut])
def list_ungrouped(
    teams: Optional[str] = Query(None, description="Команды через запятую; пусто — все с делением"),
    year: Optional[int] = Query(None, ge=1, le=9999),
    quarter: Optional[int] = Query(None, ge=1, le=4),
    db: Session = Depends(get_db),
) -> List[UngroupedEmployeeOut]:
    """Сотрудники без группы в квартале — для плашки в «Ресурсах».

    То же правило, что у сводки ресурса сценария и запрета утверждения
    (``ss.ungrouped_members``): активный участник команды с делением, у кого
    нет записи распределения на первый день участия в квартале. Без года или
    квартала — текущий квартал. Команды без деления пропускаются.
    """
    today = date.today()
    if year is None or quarter is None:
        year, quarter = today.year, (today.month - 1) // 3 + 1
    q_start, q_end = quarter_bounds(year, quarter)
    requested = [t.strip() for t in (teams or "").split(",") if t.strip()]
    if not requested:
        requested = [
            name
            for (name,) in db.query(Team.name).filter(Team.has_subgroups.is_(True))
        ]
    missing = {
        team: ss.ungrouped_members(db, team, q_start, q_end) for team in set(requested)
    }
    ids = {emp_id for emp_ids in missing.values() for emp_id in emp_ids}
    names: dict[str, str] = (
        {
            emp_id: name
            for emp_id, name in db.query(Employee.id, Employee.display_name).filter(
                Employee.id.in_(ids)
            )
        }
        if ids
        else {}
    )
    return sorted(
        (
            UngroupedEmployeeOut(
                employee_id=emp_id, display_name=names.get(emp_id) or emp_id, team=team
            )
            for team, emp_ids in missing.items()
            for emp_id in emp_ids
        ),
        key=lambda e: (e.team, e.display_name, e.employee_id),
    )


@router.patch("/registry/{name}", response_model=TeamOut, dependencies=_admin_only)
def patch_registry(name: str, data: TeamPatch, db: Session = Depends(get_db)) -> TeamOut:
    """Настройки команды: деление на группы, учёт тестировщиков в сценариях.

    Открытые сценарии у других пользователей пересчитает событие роутера
    («employees» обновляет и планирование).
    """
    service = TeamRegistryService(db)
    if data.has_subgroups is not None:
        service.set_has_subgroups(name, data.has_subgroups)
    if data.counts_qa is not None:
        service.set_counts_qa(name, data.counts_qa)
    team = service.get(name)
    if team is None:
        raise HTTPException(status_code=404, detail="Команда не найдена")
    return _to_out(team)


@router.post(
    "/registry/{name}/subgroups",
    response_model=SubgroupOut,
    status_code=201,
    dependencies=_admin_only,
)
def create_subgroup(
    name: str, data: SubgroupIn, db: Session = Depends(get_db)
) -> SubgroupOut:
    try:
        group = TeamRegistryService(db).add_subgroup(name, data.name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return SubgroupOut.model_validate(group)


@router.patch(
    "/subgroups/{subgroup_id}", response_model=SubgroupOut, dependencies=_admin_only
)
def rename_subgroup(
    subgroup_id: str, data: SubgroupIn, db: Session = Depends(get_db)
) -> SubgroupOut:
    return SubgroupOut.model_validate(
        TeamRegistryService(db).rename_subgroup(subgroup_id, data.name)
    )


@router.delete("/subgroups/{subgroup_id}", status_code=204, dependencies=_admin_only)
def delete_subgroup(subgroup_id: str, db: Session = Depends(get_db)) -> None:
    """Удалить группу. Приписки сотрудников и задач обнуляются каскадом."""
    TeamRegistryService(db).delete_subgroup(subgroup_id)


@router.put("/employees/{employee_id}/subgroup", status_code=204)
def set_employee_subgroup(
    employee_id: str, data: EmployeeSubgroupIn, db: Session = Depends(get_db)
) -> None:
    """Приписать сотрудника к группе внутри команды."""
    try:
        TeamRegistryService(db).assign_employee(employee_id, data.team, data.subgroup_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _records_out(records: ss.Records) -> List[SubgroupShareRecordOut]:
    return [
        SubgroupShareRecordOut(
            valid_from=r.valid_from,
            shares=[SubgroupShareItem(subgroup_id=g, percent=p) for g, p in r.shares],
        )
        for r in records
    ]


@router.get(
    "/employees/{employee_id}/subgroup-shares",
    response_model=List[SubgroupShareRecordOut],
)
def get_subgroup_shares(
    employee_id: str, team: str = Query(...), db: Session = Depends(get_db)
) -> List[SubgroupShareRecordOut]:
    """История распределения сотрудника по группам команды."""
    return _records_out(SubgroupShareService(db).history(employee_id, team))


@router.put(
    "/employees/{employee_id}/subgroup-shares",
    response_model=List[SubgroupShareRecordOut],
)
def put_subgroup_shares(
    employee_id: str, data: SubgroupShareRecordIn, db: Session = Depends(get_db)
) -> List[SubgroupShareRecordOut]:
    """Перевод или деление с даты. Запись с той же датой заменяется."""
    if len({s.subgroup_id for s in data.shares}) != len(data.shares):
        raise HTTPException(status_code=422, detail="Группа указана дважды")
    try:
        records = SubgroupShareService(db).set_record(
            employee_id,
            data.team,
            data.valid_from,
            {s.subgroup_id: s.percent for s in data.shares},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return _records_out(records)


@router.delete(
    "/employees/{employee_id}/subgroup-shares",
    response_model=List[SubgroupShareRecordOut],
)
def delete_subgroup_share(
    employee_id: str,
    team: str = Query(...),
    valid_from: Optional[date] = Query(None),
    db: Session = Depends(get_db),
) -> List[SubgroupShareRecordOut]:
    """Удалить ошибочную запись. Без даты — базовую «с начала участия»."""
    try:
        records = SubgroupShareService(db).delete_record(employee_id, team, valid_from)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return _records_out(records)
