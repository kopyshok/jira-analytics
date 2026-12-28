"""Analytics API endpoints.

Иерархический отчёт + дашборд-виджеты.
"""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.core.auth_deps import get_current_user
from app.schemas.dashboard import (
    DashboardProjectsResponse,
    DashboardNormWorkResponse,
    DashboardCategoriesResponse,
)
from app.schemas.analytics_report import AnalyticsReportResponse, IssueWorklogItem
from app.schemas.hours_balance import (
    BalanceResetRequest,
    HoursBalanceResponse,
    PaidDayRequest,
    ResetInfo,
    SubgroupFlowItem,
    PeriodInfo,
    TeamSummary,
    EmployeeBalance,
    EmployeeBalanceDetail,
    EmployeeInfo,
    EmployeeKpi,
    MonthlySummary,
    DailyEntry,
)
from app.services import mgmt_hours, team_membership
from app.services.analytics_service import AnalyticsService, parse_teams_csv
from app.services.subgroup_flow_service import flow_for_teams
from app.services.subgroup_filter import (
    employee_ids as subgroup_employee_ids,
    parse_subgroups_csv,
)
from app.services.export_service import ExportService
from app.services.event_bus import EventBroadcaster, get_event_bus
from app.services.hours_balance_service import DEFAULT_BALANCE_START, HoursBalanceService
from app.utils.period import quarter_to_dates
from app.models.employee import Employee


router = APIRouter()


# === Dashboard endpoints ===

@router.get("/dashboard/norm-work", response_model=DashboardNormWorkResponse)
def dashboard_norm_work(
    year: int = Query(..., ge=2020, le=2100),
    quarter: int = Query(..., ge=1, le=4),
    month: Optional[int] = Query(None, ge=1, le=12),
    teams: Optional[str] = Query(None, description="Команды CSV"),
    subgroups: Optional[str] = Query(None, description="Группы внутри команды CSV"),
    db: Session = Depends(get_db),
):
    """Widget 2: план/факт нормированных работ за квартал/месяц."""
    svc = AnalyticsService(db)
    try:
        return svc.get_dashboard_norm_work(
            year=year, quarter=quarter, month=month,
            teams=parse_teams_csv(teams), subgroups=parse_subgroups_csv(subgroups),
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/dashboard/categories", response_model=DashboardCategoriesResponse)
def dashboard_categories(
    year: int = Query(..., ge=2020, le=2100),
    quarter: int = Query(..., ge=1, le=4),
    month: Optional[int] = Query(None, ge=1, le=12),
    teams: Optional[str] = Query(None, description="Команды CSV"),
    subgroups: Optional[str] = Query(None, description="Группы внутри команды CSV"),
    db: Session = Depends(get_db),
):
    """Widget 3: метрики по категориям работ за квартал/месяц."""
    svc = AnalyticsService(db)
    try:
        return svc.get_dashboard_categories(
            year=year, quarter=quarter, month=month,
            teams=parse_teams_csv(teams), subgroups=parse_subgroups_csv(subgroups),
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/dashboard/projects", response_model=DashboardProjectsResponse)
def dashboard_projects(
    year: int = Query(..., ge=2020, le=2100),
    quarter: int = Query(..., ge=1, le=4),
    month: Optional[int] = Query(None, ge=1, le=12),
    teams: Optional[str] = Query(None, description="Команды CSV"),
    subgroups: Optional[str] = Query(None, description="Группы внутри команды CSV"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Widget 1: обзор проектов квартала из утверждённого сценария."""
    svc = AnalyticsService(db)
    try:
        report = svc.get_dashboard_projects(
            year=year, quarter=quarter, month=month,
            teams=parse_teams_csv(teams), subgroups=parse_subgroups_csv(subgroups),
        )
        if user.role == "manager":
            for project in report.projects:
                project.quarter_results = [r for r in project.quarter_results if r["team"] == user.default_team]
        return report
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/report", response_model=AnalyticsReportResponse)
def get_analytics_report(
    year: int,
    quarter: int,
    month: Optional[int] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    teams: Optional[str] = None,
    employee_id: Optional[str] = None,
    task_query: Optional[str] = None,
    work_type_codes: Optional[str] = None,
    category_codes: Optional[str] = None,
    hierarchy: bool = False,
    subgroups: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Иерархический отчёт Аналитики."""
    teams_list = [t.strip() for t in teams.split(",") if t.strip()] if teams else None
    wt_codes = [c.strip() for c in work_type_codes.split(",") if c.strip()] if work_type_codes else None
    cat_codes = [c.strip() for c in category_codes.split(",") if c.strip()] if category_codes else None
    return AnalyticsService(db).get_hierarchical_report(
        year=year, quarter=quarter, month=month,
        start_date=start_date, end_date=end_date,
        teams=teams_list, employee_id=employee_id,
        task_query=task_query, work_type_codes=wt_codes, category_codes=cat_codes,
        hierarchy=hierarchy, subgroups=parse_subgroups_csv(subgroups),
    )


@router.get("/report/export.xlsx")
def export_report_xlsx(
    year: int,
    quarter: int,
    month: Optional[int] = None,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    teams: Optional[str] = None,
    employee_id: Optional[str] = None,
    task_query: Optional[str] = None,
    work_type_codes: Optional[str] = None,
    category_codes: Optional[str] = None,
    columns: Optional[str] = None,
    hierarchy: bool = False,
    subgroups: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """XLSX-выгрузка иерархического отчёта Аналитики с применёнными фильтрами."""
    teams_list = [t.strip() for t in teams.split(",") if t.strip()] if teams else None
    wt_codes = [c.strip() for c in work_type_codes.split(",") if c.strip()] if work_type_codes else None
    cat_codes = [c.strip() for c in category_codes.split(",") if c.strip()] if category_codes else None
    cols = [c.strip() for c in columns.split(",") if c.strip()] if columns else []

    report = AnalyticsService(db).get_hierarchical_report(
        year=year, quarter=quarter, month=month,
        start_date=start_date, end_date=end_date,
        teams=teams_list, employee_id=employee_id,
        task_query=task_query, work_type_codes=wt_codes, category_codes=cat_codes,
        hierarchy=hierarchy, subgroups=parse_subgroups_csv(subgroups),
    )
    blob = ExportService(db).export_analytics_report_xlsx(report, cols, hierarchy=hierarchy)
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=analytics_report.xlsx"},
    )


@router.get("/report/issue/{issue_id}/worklogs", response_model=list[IssueWorklogItem])
def get_issue_worklogs_endpoint(
    issue_id: str,
    start: date,
    end: date,
    db: Session = Depends(get_db),
):
    """Плоский список ворклогов по задаче за период."""
    return AnalyticsService(db).get_issue_worklogs(issue_id, start, end)


# === Часы управления, распределённые на эпики ===


@router.get("/mgmt-hours")
def get_mgmt_hours_report(
    start: date,
    end: date,
    teams: Optional[str] = None,
    subgroups: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Отчёт «Часы управления»: эпик, проект, сотрудник, часы за период."""
    rows = mgmt_hours.report(db, start, end, parse_teams_csv(teams), parse_subgroups_csv(subgroups))
    return {
        "enabled": mgmt_hours.read_rule(db).enabled,
        "total_hours": round(sum(r["hours"] for r in rows), 2),
        "rows": rows,
    }


@router.get("/mgmt-hours/export.xlsx")
def export_mgmt_hours_xlsx(
    start: date,
    end: date,
    teams: Optional[str] = None,
    subgroups: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Тот же отчёт файлом Excel."""
    rows = mgmt_hours.report(db, start, end, parse_teams_csv(teams), parse_subgroups_csv(subgroups))
    return Response(
        content=mgmt_hours.report_xlsx(rows, start, end),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=mgmt_hours.xlsx"},
    )


# === Hours balance endpoints ===


@router.get("/dashboard/hours-balance", response_model=HoursBalanceResponse)
def dashboard_hours_balance(
    from_: Optional[date] = Query(None, alias="from"),
    to: Optional[date] = Query(None),
    teams: Optional[str] = Query(None, description="Команды CSV"),
    subgroups: Optional[str] = Query(None, description="Группы внутри команды CSV"),
    lag_days: int = Query(
        2, ge=0, le=10,
        description="Лаг в рабочих днях для правой границы окна (если to не задан)",
    ),
    year: Optional[int] = Query(None, ge=2000, le=2100),
    quarter: Optional[int] = Query(None, ge=1, le=4),
    db: Session = Depends(get_db),
):
    """Виджет баланс часов команды: переработки/автоотгулы по сотрудникам.

    Баланс копится без новогоднего обнуления (с начала учёта или со сброса
    сотрудника), а состав — на выбранный в шапке квартал: выбывший до его
    начала в виджет не попадает, хотя его часы за время в команде остались в
    отчётах.
    """
    today = date.today()
    resolved_from = from_ or DEFAULT_BALANCE_START
    svc = HoursBalanceService(db)
    resolved_to = to or svc.subtract_workdays(today, lag_days)

    team_ids = parse_teams_csv(teams)

    if team_ids:
        members_from = resolved_from
        if year and quarter:
            members_from = max(resolved_from, quarter_to_dates(year, quarter)[0])
        employee_ids = list(
            team_membership.members_overlapping(
                db, team_ids, min(members_from, resolved_to), resolved_to
            )
        )
    else:
        employee_ids = [
            row[0]
            for row in db.query(Employee.id).filter(Employee.is_active == True).all()  # noqa: E712
        ]

    # Сброс позже ухода из команды: считать у человека нечего — в виджет не
    # попадает. Сброс позже конца окна (лаг) состав не трогает.
    own = svc.own_starts(employee_ids, resolved_from)
    if team_ids:
        for start in {s for s in own.values() if s > resolved_from}:
            still = team_membership.members_overlapping(
                db, team_ids, min(start, resolved_to), resolved_to
            )
            employee_ids = [e for e in employee_ids if own[e] != start or e in still]
    # ponytail: состав групп и переток считаем от общего начала окна, а не от
    # даты каждого; по-сотрудничьи — если личные сбросы станут частыми.
    window_from = min(
        min((own[e] for e in employee_ids), default=resolved_from), resolved_to
    )

    # Баланс часов — показатель человека, поэтому режется по его доле в
    # группе за период: общий сотрудник виден в каждой своей группе целиком.
    in_subgroups = subgroup_employee_ids(
        db, parse_subgroups_csv(subgroups), team_ids, window_from, resolved_to
    )
    if in_subgroups is not None:
        employee_ids = [e for e in employee_ids if e in in_subgroups]

    result = svc.compute_team(
        employee_ids=employee_ids,
        from_=resolved_from,
        to_=resolved_to,
        teams_filter=team_ids if team_ids else None,
    )

    flow = flow_for_teams(db, team_ids, window_from, resolved_to)

    return HoursBalanceResponse(
        subgroup_flow=[
            SubgroupFlowItem(
                subgroup_id=f.subgroup_id,
                subgroup_name=f.subgroup_name,
                out_hours=f.out_hours,
                in_hours=f.in_hours,
            )
            for f in flow
        ],
        period=PeriodInfo(
            from_=result.period_from,
            to=result.period_to,
            working_days=result.working_days,
        ),
        team_summary=TeamSummary(
            employees_count=result.team_summary_employees_count,
            overtime_hours=result.team_summary_overtime_hours,
            skip_hours=result.team_summary_skip_hours,
            net_balance=result.team_summary_net_balance,
            paid_hours=result.team_summary_paid_hours,
        ),
        employees=[
            EmployeeBalance(
                id=e.id,
                full_name=e.full_name,
                role_label=e.role_label,
                avatar_url=e.avatar_url,
                initials=e.initials,
                balance_hours=e.balance_hours,
                overtime_days=e.overtime_days,
                overtime_hours=e.overtime_hours,
                skip_days=e.skip_days,
                skip_hours=e.skip_hours,
                sparkline=e.sparkline,
                left_at=e.left_at,
                paid_days=e.paid_days,
                paid_hours=e.paid_hours,
                reset_date=e.reset_date,
            )
            for e in result.employees
        ],
    )


@router.put("/dashboard/hours-balance/reset")
def dashboard_hours_balance_reset(
    body: BalanceResetRequest,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Сброс отклонений до даты у перечисленных сотрудников; без даты — убрать сброс."""
    if body.reset_date is not None and body.reset_date < DEFAULT_BALANCE_START:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Счёт ведётся с {DEFAULT_BALANCE_START:%d.%m.%Y} — "
                "более ранняя дата ничего не изменит"
            ),
        )
    by = user.display_name  # снимок до commit (см. ORM caveat)
    updated = HoursBalanceService(db).set_reset(body.employee_ids, body.reset_date, by)
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["hours_balance"]})
    return {"updated": updated}


@router.put("/dashboard/hours-balance/{employee_id}/paid-days")
def dashboard_hours_balance_paid_day(
    employee_id: str,
    body: PaidDayRequest,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    event_bus: EventBroadcaster = Depends(get_event_bus),
):
    """Отметить переработку дня оплаченной (или снять отметку)."""
    if db.get(Employee, employee_id) is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    by = user.display_name
    HoursBalanceService(db).set_paid(employee_id, body.day, body.paid, by)
    event_bus.publish_nowait({"type": "entity_changed", "entities": ["hours_balance"]})
    return {"day": body.day, "paid": body.paid}


@router.get("/dashboard/hours-balance/{employee_id}", response_model=EmployeeBalanceDetail)
def dashboard_hours_balance_employee(
    employee_id: str,
    from_: Optional[date] = Query(None, alias="from"),
    to: Optional[date] = Query(None),
    teams: Optional[str] = Query(None, description="Команды CSV"),
    lag_days: int = Query(
        2, ge=0, le=10,
        description="Лаг в рабочих днях для правой границы окна (если to не задан)",
    ),
    db: Session = Depends(get_db),
):
    """Drill-in: посуточный баланс часов одного сотрудника."""
    today = date.today()
    resolved_from = from_ or DEFAULT_BALANCE_START
    svc = HoursBalanceService(db)
    resolved_to = to or svc.subtract_workdays(today, lag_days)
    team_ids = parse_teams_csv(teams)
    try:
        result = svc.compute_employee(
            employee_id=employee_id,
            from_=resolved_from,
            to_=resolved_to,
            teams_filter=team_ids if team_ids else None,
        )
    except ValueError:
        raise HTTPException(status_code=404, detail="Employee not found")

    return EmployeeBalanceDetail(
        employee=EmployeeInfo(
            id=result.employee_id,
            full_name=result.full_name,
            role_label=result.role_label,
            team_label=result.team_label,
            avatar_url=result.avatar_url,
            initials=result.initials,
        ),
        period=PeriodInfo(
            from_=result.period_from,
            to=result.period_to,
            working_days=sum(
                1 for d in result.days
                if d.kind in ("norm", "overtime", "paid", "skip")
            ),
        ),
        kpi=EmployeeKpi(
            balance_hours=result.balance_hours,
            overtime_days=result.overtime_days,
            overtime_hours=result.overtime_hours,
            skip_days=result.skip_days,
            skip_hours=result.skip_hours,
            paid_days=result.paid_days,
            paid_hours=result.paid_hours,
        ),
        reset=ResetInfo(date=result.reset_date, by=result.reset_by, at=result.reset_at)
        if result.reset_date
        else None,
        monthly=[
            MonthlySummary(
                year=m.year,
                month=m.month,
                label=m.label,
                balance=m.balance,
                overtime_days=m.overtime_days,
                skip_days=m.skip_days,
            )
            for m in result.monthly
        ],
        days=[
            DailyEntry(
                day=d.day,
                norm=d.norm,
                fact=d.fact,
                delta=d.delta,
                kind=d.kind,
                absence_label=d.absence_label,
                paid_hours=d.paid_hours,
                overtime_hours=d.overtime_hours,
                paid_by=d.paid_by,
                paid_at=d.paid_at,
            )
            for d in result.days
        ],
    )


