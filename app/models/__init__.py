"""SQLAlchemy models."""

from app.models.base import TimestampMixin, SyncedMixin, generate_uuid
from app.models.employee import Employee
from app.models.employee_alias import EmployeeAccountAlias
from app.models.employee_team import EmployeeTeam
from app.models.employee_subgroup_share import EmployeeSubgroupShare
from app.models.project import Project
from app.models.issue import Issue
from app.models.issue_link import IssueLink
from app.models.project_stage import ProjectStage
from app.models.worklog import Worklog
from app.models.comment import Comment
from app.models.sync_state import SyncState
from app.models.scope_project import ScopeProject
from app.models.scope_root import ScopeRoot
from app.models.category_mapping import CategoryMapping
from app.models.category_override import CategoryOverride
from app.models.worklog_quality_rule import WorklogQualityRule
from app.models.absence import Absence
from app.models.absence_reason import AbsenceReason
from app.models.mandatory_work_type import MandatoryWorkType
from app.models.role_capacity_rule import RoleCapacityRule
from app.models.employee_capacity_override import EmployeeCapacityOverride
from app.models.involvement_default import InvolvementDefault
from app.models.employee_personal_setting import EmployeePersonalNormed, EmployeePersonalSetting
from app.models.backlog_item import BacklogItem
from app.models.planning_scenario import PlanningScenario
from app.models.project_ai_summary import ProjectAISummary
from app.models.scenario_allocation import ScenarioAllocation
from app.models.app_setting import AppSetting
from app.models.category import Category
from app.models.hierarchy_rule import HierarchyRule
from app.models.hours_balance_adjustment import HoursBalancePaidDay, HoursBalanceReset
from app.models.production_calendar_day import ProductionCalendarDay
from app.models.role import Role
from app.models.scenario_rule import ScenarioRule
from app.models.scenario_revision import ScenarioRevision
from app.models.scenario_revision_item import ScenarioRevisionItem
from app.models.scenario_capacity_snapshot import ScenarioCapacitySnapshot
from app.models.scenario_norm_snapshot import ScenarioNormSnapshot
from app.models.scenario_absence_snapshot import ScenarioAbsenceSnapshot
from app.models.scenario_team_snapshot import ScenarioTeamSnapshot
from app.models.scenario_calendar_snapshot import ScenarioCalendarSnapshot
from app.models.scenario_rules_snapshot import ScenarioRulesSnapshot
from app.models.scenario_allocation_snapshot import ScenarioAllocationSnapshot
from app.models.scenario_allocation_breakdown_snapshot import ScenarioAllocationBreakdownSnapshot
from app.models.scenario_dictionary_snapshot import ScenarioDictionarySnapshot
from app.models.sync_schedule import SyncSchedule
from app.models.sync_run import SyncRun
from app.models.user import User, UserRole  # noqa: F401
from app.models.scheduled_block import ScheduledBlock
from app.models.scheduled_block_role import ScheduledBlockRole
from app.models.scheduled_block_employee import ScheduledBlockEmployee
from app.models.team_work_type_override import TeamWorkTypeOverride
from app.models.resource_plan import ResourcePlan
from app.models.resource_plan_assignment import ResourcePlanAssignment
from app.models.resource_plan_watch import ResourcePlanWatch
from app.models.release_note import ReleaseNote
from app.models.plan_item_dependency import PlanItemDependency
from app.models.plan_conflict import PlanConflict
from app.models.phase_predecessor import PhasePredecessor
from app.models.confluence_page_cache import ConfluencePageCache
from app.models.theme import Theme
from app.models.issue_classification import IssueClassification
from app.models.work_type_report_snapshot import WorkTypeReportSnapshot
from app.models.work_type_report_layout import WorkTypeReportLayout
from app.models.executive_snapshot import ExecutiveSnapshot
from app.models.user_rp_preferences import UserRpPreferences
from app.models.feedback import FeedbackItem, FeedbackKind
from app.models.usage_event import UsageEvent, UsageEventType
from app.models.usage_daily import UsageDaily
from app.models.plan_audit import PlanAudit  # noqa: F401
from app.models.work_desk import WorkDesk  # noqa: F401
from app.models.team_desk_daily_rate import TeamDeskDailyRate  # noqa: F401
from app.models.team_desk_mark import TeamDeskMark  # noqa: F401
from app.models.team import Team, TeamSubgroup  # noqa: F401
from app.models.team_onboarding_mark import TeamOnboardingMark  # noqa: F401
from app.models.perf import PerfMinute, PerfServerSnapshot, PerfSlowRequest  # noqa: F401
from app.models.kpi import (
    KpiMetric, KpiProfile, KpiProfileMetric, KpiProfileRole, KpiCycleTimeNorm, KpiApproval,
)
from app.models.jira_migration import JiraMigrationDecision, JiraMigrationReport  # noqa: F401
from app.models.console_run import ConsoleRun  # noqa: F401

__all__ = [
    "TimestampMixin",
    "SyncedMixin",
    "generate_uuid",
    "Employee",
    "EmployeeAccountAlias",
    "EmployeeTeam",
    "EmployeeSubgroupShare",
    "Project",
    "HoursBalancePaidDay",
    "HoursBalanceReset",
    "Issue",
    "IssueLink",
    "ProjectStage",
    "Worklog",
    "Comment",
    "SyncState",
    "ScopeProject",
    "ScopeRoot",
    "CategoryMapping",
    "CategoryOverride",
    "WorklogQualityRule",
    "Absence",
    "AbsenceReason",
    "MandatoryWorkType",
    "RoleCapacityRule",
    "EmployeeCapacityOverride",
    "InvolvementDefault",
    "EmployeePersonalSetting",
    "EmployeePersonalNormed",
    "BacklogItem",
    "PlanningScenario",
    "ProjectAISummary",
    "ScenarioAllocation",
    "AppSetting",
    "Category",
    "HierarchyRule",
    "ProductionCalendarDay",
    "Role",
    "ScenarioRule",
    "ScenarioRevision",
    "ScenarioRevisionItem",
    "ScenarioCapacitySnapshot",
    "ScenarioNormSnapshot",
    "ScenarioAbsenceSnapshot",
    "ScenarioTeamSnapshot",
    "ScenarioCalendarSnapshot",
    "ScenarioRulesSnapshot",
    "ScenarioAllocationSnapshot",
    "ScenarioAllocationBreakdownSnapshot",
    "ScenarioDictionarySnapshot",
    "SyncSchedule",
    "SyncRun",
    "User",
    "UserRole",
    "ScheduledBlock",
    "ScheduledBlockRole",
    "ScheduledBlockEmployee",
    "TeamWorkTypeOverride",
    "ResourcePlan",
    "ResourcePlanAssignment",
    "ResourcePlanWatch",
    "ReleaseNote",
    "PlanItemDependency",
    "PlanConflict",
    "PhasePredecessor",
    "ConfluencePageCache",
    "Theme",
    "IssueClassification",
    "WorkTypeReportSnapshot",
    "WorkTypeReportLayout",
    "ExecutiveSnapshot",
    "UserRpPreferences",
    "FeedbackItem",
    "FeedbackKind",
    "UsageEvent",
    "UsageEventType",
    "UsageDaily",
    "PlanAudit",
    "WorkDesk",
    "TeamDeskDailyRate",
    "TeamDeskMark",
    "KpiMetric",
    "KpiProfile",
    "KpiProfileMetric",
    "KpiProfileRole",
    "KpiCycleTimeNorm",
    "KpiApproval",
    "Team",
    "TeamSubgroup",
    "TeamOnboardingMark",
    "PerfMinute",
    "PerfSlowRequest",
    "PerfServerSnapshot",
    "JiraMigrationReport",
    "JiraMigrationDecision",
    "ConsoleRun",
]
