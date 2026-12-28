"""Кто из команд уже взял мультикомандную RFA в план (только чтение).

Каждая команда планирует проект в своём сценарии. В старых версиях включали эпик.
Отсчёт — от заданного квартала: у строки сценария это квартал сценария, без
него — сегодняшний. По каждой команде-участнице считаем:

- ``taken`` — проект или хотя бы один эпик команды включён в утверждённый
  сценарий своей команды квартала отсчёта или более позднего (черновики и
  сценарии другой команды не в счёт);
- ``done`` — иначе, если хотя бы один эпик команды выполнен (закрыт в Jira, не
  отменён); к нему — последний утверждённый квартал, где эпик был в плане;
- ``past`` — иначе, если проект или эпик команды был в утверждённом сценарии
  только до квартала отсчёта; к нему — эти сценарии;
- ``not_taken`` — эпик есть, но в план его не брали;
- ``no_epic`` — у команды нет эпика под этой RFA.

«В плане» и «выполнен» оба засчитываются в «в плане у K из N»; «был в плане» —
отдельным числом «было у M».

Участники — команды из поля Jira «участвующие команды» (в его порядке),
команда самой RFA и команды, которые завели под ней эпик, хотя в поле их нет.
Эпик — любой не отменённый прямой потомок RFA с командой, кроме листовых задач
по правилам иерархии (задачи и подзадачи OS/PMD и т.п.).

Четыре запроса на любой набор RFA: сами RFA, правила иерархии, их эпики,
включения проектов и эпиков в утверждённые сценарии.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Optional

from sqlalchemy.orm import Session

from app.models import BacklogItem, Issue, PlanningScenario, Project, ScenarioAllocation
from app.services.backlog_service import (
    CANCEL_STATUSES,
    is_initiative_type,
    parse_participating_teams,
    teams_make_multi_team,
)
from app.services.hierarchy_rules import is_planning_leaf, load_rules

TakeStatus = Literal["taken", "done", "past", "not_taken", "no_epic"]
TAKEN: TakeStatus = "taken"
DONE: TakeStatus = "done"
PAST: TakeStatus = "past"
NOT_TAKEN: TakeStatus = "not_taken"
NO_EPIC: TakeStatus = "no_epic"
# Засчитываются в «в плане у K из N».
COUNTED: frozenset[TakeStatus] = frozenset({TAKEN, DONE})

_CHUNK = 500


@dataclass(frozen=True)
class ScenarioMark:
    """Утверждённый сценарий, в который команда включила проект или свой эпик."""

    id: str
    name: str
    year: int
    quarter: int

    @property
    def label(self) -> str:
        return f"{self.quarter} кв. {self.year}"


@dataclass
class TeamTake:
    """Статус одной команды-участницы.

    ``scenarios``: у «в плане» — сценарии квартала отсчёта и более поздних; у
    «выполнен» — последний утверждённый, где был выполненный эпик (или пусто);
    у «был в плане» — сценарии кварталов до квартала отсчёта.
    """

    team: str
    status: TakeStatus
    scenarios: list[ScenarioMark] = field(default_factory=list)


@dataclass
class RfaProgress:
    """Статусы всех участников одной RFA."""

    teams: list[TeamTake]

    @property
    def taken(self) -> int:
        """K: команды, которые взяли работу в план или уже выполнили её."""
        return sum(1 for t in self.teams if t.status in COUNTED)

    @property
    def past(self) -> int:
        """M: команды, у которых работа была в плане только в прошлых кварталах."""
        return sum(1 for t in self.teams if t.status == PAST)

    @property
    def total(self) -> int:
        return len(self.teams)

    def status_of(self, team: Optional[str]) -> Optional[TakeStatus]:
        for t in self.teams:
            if t.team == team:
                return t.status
        return None


@dataclass(frozen=True)
class RowProgress:
    """Плашка строки: RFA, к которой строка относится, и статус её команды."""

    rfa: RfaProgress
    own_team: Optional[str]
    own_status: Optional[TakeStatus]


@dataclass(frozen=True)
class _Epic:
    rfa_id: str
    team: str
    done: bool


def _chunks(ids: list[str]) -> Iterator[list[str]]:
    for start in range(0, len(ids), _CHUNK):
        yield ids[start : start + _CHUNK]


def _quarter_number(raw: Optional[str]) -> Optional[int]:
    """«Q4» → 4. Пусто или мусор — None."""
    if not raw:
        return None
    digits = raw.strip().upper().removeprefix("Q")
    return int(digits) if digits.isdigit() and 1 <= int(digits) <= 4 else None


def _mark_key(m: ScenarioMark) -> tuple[int, int, str]:
    return (m.year, m.quarter, m.name)


def multi_team_progress(
    db: Session,
    rfa_issue_ids: Iterable[str],
    today: Optional[date] = None,
    period: Optional[tuple[int, int]] = None,
) -> dict[str, RfaProgress]:
    """Статусы команд по каждой мультикомандной RFA из набора.

    ``rfa_issue_ids`` — id задач; не мультикомандные и несуществующие молча
    пропускаются, поэтому можно передать всех кандидатов разом (сами строки и
    их родителей). ``period`` — квартал отсчёта (год, номер): квартал сценария;
    без него — квартал ``today`` (по умолчанию сегодня).
    """
    ids = list({i for i in rfa_issue_ids if i})
    if not ids:
        return {}
    today = today or date.today()
    current = period or (today.year, (today.month - 1) // 3 + 1)

    rfas: dict[str, tuple[Optional[str], list[str]]] = {}
    projects: set[str] = set()
    for chunk in _chunks(ids):
        for rfa_id, team, raw, issue_type in (
            db.query(Issue.id, Issue.team, Issue.participating_teams, Issue.issue_type)
            .filter(Issue.id.in_(chunk))
            .all()
        ):
            if teams_make_multi_team(team, raw):
                rfas[rfa_id] = (team, parse_participating_teams(raw))
                if is_initiative_type(issue_type):
                    projects.add(rfa_id)
    if not rfas:
        return {}

    # Эпики: прямые потомки RFA с командой, кроме отменённых и листовых задач.
    rules = load_rules(db)
    epics: dict[str, _Epic] = {}
    for chunk in _chunks(list(rfas)):
        for epic_id, rfa_id, team, status, status_category, issue_type, project_key in (
            db.query(
                Issue.id,
                Issue.parent_id,
                Issue.team,
                Issue.status,
                Issue.status_category,
                Issue.issue_type,
                Project.key,
            )
            .outerjoin(Project, Issue.project_id == Project.id)
            .filter(Issue.parent_id.in_(chunk))
            .all()
        ):
            if not team or status in CANCEL_STATUSES:
                continue
            if is_planning_leaf(
                rules, project_key=project_key or "", issue_type=issue_type or "", has_parent=True
            ):
                continue
            epics[epic_id] = _Epic(rfa_id, team, status_category == "done")

    epic_teams: dict[str, set[str]] = {}
    done_teams: dict[str, set[str]] = {}
    for epic in epics.values():
        epic_teams.setdefault(epic.rfa_id, set()).add(epic.team)
        if epic.done:
            done_teams.setdefault(epic.rfa_id, set()).add(epic.team)

    # Включения проектов и этапов: квартал отсчёта и более поздние — «в плане»,
    # более ранние — «был в плане»; у выполненных эпиков — все, для подписи.
    planned: dict[tuple[str, str], set[ScenarioMark]] = {}  # (rfa_id, team) → сценарии
    past: dict[tuple[str, str], set[ScenarioMark]] = {}
    done_marks: dict[tuple[str, str], set[ScenarioMark]] = {}
    for chunk in _chunks(list(projects.union(epics))):
        for issue_id, sid, name, year, quarter, scenario_team in (
            db.query(
                BacklogItem.issue_id,
                PlanningScenario.id,
                PlanningScenario.name,
                PlanningScenario.year,
                PlanningScenario.quarter,
                PlanningScenario.team,
            )
            .join(ScenarioAllocation, ScenarioAllocation.backlog_item_id == BacklogItem.id)
            .join(PlanningScenario, PlanningScenario.id == ScenarioAllocation.scenario_id)
            .filter(
                BacklogItem.issue_id.in_(chunk),
                PlanningScenario.status == "approved",
                ScenarioAllocation.included_flag.is_(True),
            )
            .all()
        ):
            q = _quarter_number(quarter)
            if year is None or q is None:
                continue
            mark = ScenarioMark(sid, name, year, q)
            targets = []
            epic = epics.get(issue_id)
            # В старом общем сценарии команда однозначно задана самим этапом.
            if epic and scenario_team in (None, epic.team):
                targets.append(epic)
            # Для общего проекта команду определяет сценарий, а не владелец Jira.
            if issue_id in projects and scenario_team and (
                scenario_team == rfas[issue_id][0] or scenario_team in rfas[issue_id][1]
            ):
                targets.append(_Epic(issue_id, scenario_team, scenario_team in done_teams.get(issue_id, ())))
            for target in targets:
                key = (target.rfa_id, target.team)
                if (year, q) >= current:
                    planned.setdefault(key, set()).add(mark)
                else:
                    past.setdefault(key, set()).add(mark)
                if target.done:
                    done_marks.setdefault(key, set()).add(mark)

    result: dict[str, RfaProgress] = {}
    for rfa_id, (rfa_team, participating) in rfas.items():
        with_epic = epic_teams.get(rfa_id, set())
        with_done = done_teams.get(rfa_id, set())
        order = list(dict.fromkeys(participating))
        if rfa_team and rfa_team not in order:
            order.append(rfa_team)
        order += sorted(with_epic - set(order))
        teams: list[TeamTake] = []
        for team in order:
            key = (rfa_id, team)
            if key in planned:
                teams.append(TeamTake(team, TAKEN, sorted(planned[key], key=_mark_key)))
            elif team in with_done:
                last = max(done_marks.get(key, set()), key=_mark_key, default=None)
                teams.append(TeamTake(team, DONE, [last] if last else []))
            elif key in past:
                teams.append(TeamTake(team, PAST, sorted(past[key], key=_mark_key)))
            elif team in with_epic:
                teams.append(TeamTake(team, NOT_TAKEN))
            else:
                teams.append(TeamTake(team, NO_EPIC))
        result[rfa_id] = RfaProgress(teams=teams)
    return result


def row_progress(
    progress_by_rfa: Mapping[str, RfaProgress],
    *,
    issue_id: Optional[str],
    parent_id: Optional[str],
    team: Optional[str],
) -> Optional[RowProgress]:
    """Плашка строки: сама RFA или эпик мультикомандной RFA. Иначе — None.

    Строка, которая сама мультикомандная, показывает свою RFA, даже если её
    родитель тоже мультикомандный.
    """
    rfa = progress_by_rfa.get(issue_id) if issue_id else None
    if rfa is None and parent_id:
        rfa = progress_by_rfa.get(parent_id)
    if rfa is None:
        return None
    return RowProgress(rfa=rfa, own_team=team, own_status=rfa.status_of(team))
