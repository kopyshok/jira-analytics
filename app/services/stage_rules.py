"""Настройки определения этапов и учёта преданализа по командам."""
from fnmatch import fnmatchcase
from typing import Literal
import re
from pydantic import BaseModel, field_validator
from sqlalchemy import case
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import ColumnElement
from fastapi import HTTPException
from app.models import Issue, ProjectStage
from app.models.team import Team
from app.services import mgmt_hours
from app.services.plan_common import subtree_ids

EPICS = ("Эпик","Epic")

class Rules(BaseModel):
    discovery: str = ""
    delivery: str = ""
    include_research: bool = False

    @field_validator("discovery","delivery")
    @classmethod
    def masks(cls, value):
        if not value.strip():
            return ""
        parts = [s.strip().upper() for s in value.split(",")]
        if len(parts)>30 or any(not re.fullmatch(r"[A-Z0-9_*?-]{1,80}",s) for s in parts):
            raise ValueError("Введите маски ключей через запятую, например PRJ-*")
        return ", ".join(dict.fromkeys(parts))

    def classify(self, key, issue_type):
        if issue_type not in EPICS:
            return None
        kinds = [kind for kind in ("discovery","delivery")
                 if any(fnmatchcase(key.upper(),m) for m in getattr(self,kind).split(", ") if m)]
        return "conflict" if len(kinds)>1 else next(iter(kinds),None)

def read_rules(team):
    return Rules.model_validate_json(team.stage_rules) if team and team.stage_rules else Rules()

def team_row(db,name):
    team=db.query(Team).filter_by(name=name).one_or_none()
    if not team:
        raise HTTPException(404,"Команда не найдена")
    return team

def project_epics(db, issues):
    """Эпики под инициативами основной или участвующей команды."""
    from app.services.project_stages import _initiative, _participates
    epics = [e for e in issues if e.issue_type in EPICS and e.parent_id and e.team]
    if not epics:
        return set()
    parents = {p.id: p for p in db.query(Issue.id, Issue.issue_type, Issue.team, Issue.participating_teams)
               .filter(Issue.id.in_({e.parent_id for e in epics})) if _initiative(p)}
    return {e.id for e in epics if e.parent_id in parents and _participates(parents[e.parent_id], e.team)}


def apply_rules(db, name, rules):
    team=team_row(db,name)
    team.stage_rules=rules.model_dump_json()
    count=conflicts=0
    epics=db.query(Issue).filter(Issue.team==name,Issue.issue_type.in_(EPICS)).all()
    eligible=project_epics(db,epics)
    for issue in epics:
        issue.auto_stage=rules.classify(issue.key,issue.issue_type) if issue.id in eligible else None
        count+=issue.auto_stage in ("discovery","delivery")
        conflicts+=issue.auto_stage=="conflict"
    db.commit()
    return dict(matched=count,conflicts=conflicts)

def on_import(db,issue,previous_team):
    if previous_team!=issue.team or issue.issue_type not in EPICS:
        issue.manual_stage=None
    issue.auto_stage=None
    if issue.issue_type in EPICS and project_epics(db,[issue]):
        rules=read_rules(db.query(Team).filter_by(name=issue.team).one_or_none())
        issue.auto_stage=rules.classify(issue.key,issue.issue_type)

def resolved(issue,stage=None):
    if stage and stage.team==issue.team and stage.parent_id==issue.parent_id and stage.kind in ("discovery","delivery"):
        return stage.kind
    return issue.manual_stage or (issue.auto_stage if issue.auto_stage!="conflict" else None)

class Choice(BaseModel):
    kind: Literal["discovery","delivery","auto"]
    team: str
    previous: str | None
    linked: str | None = None

def choose(db,iid,data,user):
    if db.get_bind().dialect.name=="sqlite":
        from sqlalchemy import false, update
        db.execute(update(Issue).where(false()).values(manual_stage=None))
    issue=db.query(Issue).filter_by(id=iid).with_for_update().one_or_none()
    if not issue or issue.issue_type not in EPICS or not issue.team or issue.team!=data.team:
        raise HTTPException(409,"Эпик или команда изменились")
    if not project_epics(db,[issue]):
        raise HTTPException(409,"Этап можно назначить только эпику внутри проекта команды")
    if user.role.value=="manager" and issue.team!=user.default_team:
        raise HTTPException(403,"Нельзя менять этап другой команды")
    stage=db.get(ProjectStage,iid)
    if stage and (stage.team!=issue.team or stage.parent_id!=issue.parent_id):
        stage=None
    if resolved(issue,stage)!=data.previous:
        raise HTTPException(409,"Тип уже изменён. Обновите список")
    kind=data.kind if data.kind!="auto" else None
    if stage:
        from app.models.base import generate_uuid
        target=kind or issue.auto_stage
        if target not in ("delivery","discovery"):
            raise HTTPException(409,"Нет однозначного правила для сохранённого этапа")
        if stage.peer_id and target!=stage.kind:
            other=db.get(ProjectStage,stage.peer_id,with_for_update=True)
            peer=db.get(Issue,stage.peer_id,with_for_update=True)
            if (not other or not peer or not data.linked or data.linked!=peer.key or other.peer_id!=iid
                    or peer.team!=issue.team or other.team!=issue.team or peer.parent_id!=issue.parent_id
                    or other.parent_id!=issue.parent_id or peer.issue_type not in EPICS):
                raise HTTPException(409,"Связь изменилась. Обновите список")
            other.kind=peer.manual_stage=stage.kind
            other.version=generate_uuid()
        stage.kind=target
        stage.version=generate_uuid()
    issue.manual_stage=kind
    db.commit()
    return {"kind":resolved(issue,stage)}

def research(db):
    """Только явно выделенные задачи исследований внутри Discovery и их подзадачи."""
    epic=aliased(Issue)
    rows=db.query(Issue.id,epic,ProjectStage,Team.stage_rules).join(
        epic,Issue.parent_id==epic.id).outerjoin(ProjectStage,ProjectStage.issue_id==epic.id).outerjoin(
        Team,Team.name==epic.team).filter(Issue.assigned_category=="research_discovery",
        Issue.issue_type.notin_(EPICS),epic.issue_type.in_(EPICS)).all()
    result={}
    eligible=project_epics(db,[row[1] for row in rows])
    for iid,parent,stage,raw in rows:
        if parent.id in eligible and resolved(parent,stage)=="discovery":
            result[iid]=bool(raw and Rules.model_validate_json(raw).include_research)
    return {child:result[root] for root,children in subtree_ids(db,list(result)).items() for child in children}

def separate_research(db: Session) -> set[str]:
    """Списания, исключаемые из проектного факта по правилу команды."""
    return {iid for iid, include in research(db).items() if not include}


def project_only(db,trees):
    separate = separate_research(db)
    return {key:ids-separate for key,ids in trees.items()}


def worklog_category(db: Session) -> ColumnElement[str | None]:
    """Категория списания в отчётах без перезаписи исторических задач.

    Старая метка исследования на эпике Discovery относится ко всему этапу.
    Только явно выделенный преданализ можно учитывать отдельно от проекта.
    """
    from app.services.backlog_service import BACKLOG_CATEGORY

    legacy = db.query(Issue, ProjectStage).outerjoin(
        ProjectStage, ProjectStage.issue_id == Issue.id,
    ).filter(Issue.issue_type.in_(EPICS), Issue.category == "research_discovery").all()
    roots = project_epics(db, [epic for epic, stage in legacy if resolved(epic, stage) == "discovery"])
    project_ids = {iid for ids in subtree_ids(db, list(roots)).values() for iid in ids}
    for iid, include in research(db).items():
        if include:
            project_ids.add(iid)
        else:
            project_ids.discard(iid)
    whens = []
    # Распределённые часы управления — своя категория, на каком бы эпике ни лежали.
    if mgmt_hours.read_rule(db).enabled:
        whens.append((mgmt_hours.is_mgmt(db), mgmt_hours.CATEGORY))
    if project_ids:
        whens.append(((Issue.category == "research_discovery") & Issue.id.in_(project_ids), BACKLOG_CATEGORY))
    if not whens:
        return Issue.category.label("category")
    return case(*whens, else_=Issue.category).label("category")
