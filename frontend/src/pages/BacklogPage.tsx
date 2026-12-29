import './BacklogTree.css';
import { ProjectOffers, ContextProject } from '../components/ProjectOffers';
import { useTeamEstimate } from '../components/TeamEstimate';
import { ResultButton } from '../components/planning/QuarterResultsLazy';
import { useApprovedDeliveries, useScenarioResourceSummary } from '../hooks/usePlanning';
import { groupStages, projectColumns } from '../components/PreviewProjects';
import BacklogGroupSections from '../components/BacklogGroupSections';
import { ProjectGroups } from '../components/ProjectGroups';
import { hasGroupSplit, projectGroupIds, rowHours, visibleGroupHours } from '../utils/projectGroups';
import { StageEditor, StageManager } from '../components/ProjectStages';
import { labels as stageLabels, useProjectStages, type Stage } from '../hooks/useProjectStages';
import { useMemo, useRef, useState, type HTMLAttributes } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import {
  App, Button, Input, InputNumber, Popconfirm, Popover, Progress, Select, Space, Switch, Table, Tabs, Tag, Tooltip, Typography, type TableProps,
} from 'antd';
import {
  RightOutlined, ArrowRightOutlined, CheckOutlined, CloseOutlined, DeleteOutlined, EditOutlined,
  InboxOutlined, LinkOutlined, PlusOutlined, ReloadOutlined, SettingOutlined, UndoOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import backlogHelp from '../../../docs/help/backlog.md?raw';
import { useRegisterHelp } from '../contexts/HelpContext';
import PageHeader from '../components/shared/PageHeader';
import BacklogManualModal from '../components/backlog/BacklogManualModal';
import BacklogLinkJiraModal from '../components/backlog/BacklogLinkJiraModal';
import BacklogPlanningParamsModal from '../components/backlog/BacklogPlanningParamsModal';
import InPlanSwitch from '../components/backlog/InPlanSwitch';
import MinorChangesCard from '../components/backlog/MinorChangesCard';
import EstimateDisputePopover from '../components/backlog/EstimateDisputePopover';
import MultiTeamProgressTag from '../components/shared/MultiTeamProgressTag';
import CustomerSelect from '../components/shared/CustomerSelect';
import { customerOptions } from '../utils/customerOptions';
import { inPlanRole, isOffPlan } from '../utils/inPlan';
import { countDisputed, filterDisputed, hasDispute } from '../utils/estimateDisputes';
import { statusTagColor } from '../utils/status';
import { daysSince, formatDateOnly } from '../utils/format';
import { DARK_THEME } from '../utils/constants';
import { useQueryClient } from '@tanstack/react-query';
import { useTeamRegistry } from '../hooks/useTeamRegistry';
import { useSetIssueSubgroup } from '../hooks/useIssueTree';
import {
  useBacklogItems, useUpdateBacklogItem, useDeleteBacklogItem, useSetProjectIncluded, useSetProjectPriority, useSetProjectPerson,
  useArchiveBacklogItem, useRestoreBacklogItem, useRefreshFromJira, useSetBacklogIncluded,
  useBacklogIncludedPending,
} from '../hooks/useBacklog';
import type { PersonField } from '../api/planning';
import type { BacklogRefreshProgress } from '../api/backlog';
import { useGlobalPeriod } from '../hooks/useGlobalPeriod';
import { useGlobalTeamFilter } from '../hooks/useGlobalTeamFilter';
import { useJiraBaseUrl, useQuarterResultsEnabled, useSyncBlocked } from '../hooks/useSettings';
import { SYNC_BLOCKED_TEXT } from '../utils/syncBlocked';
import { useEmployees } from '../hooks/useCapacity';
import { useRoles } from '../hooks/useRoles';
import { getRoleColor } from '../utils/roles';
import { OPO_COLOR, foldOpo } from '../utils/opo';
import { useOpoCutoff } from '../hooks/useOpoCutoff';
import BacklogRoleCell from '../components/planning/BacklogRoleCell';
import type {
  BacklogItemResponse, BacklogView, PlanRole,
} from '../types/api';
import { plural } from '../utils/plural';

type EstimateField = 'estimate_analyst_hours' | 'estimate_dev_hours' | 'estimate_qa_hours' | 'estimate_opo_hours';

const FIELD_ROLE: Record<EstimateField, PlanRole> = {
  estimate_analyst_hours: 'analyst',
  estimate_dev_hours: 'dev',
  estimate_qa_hours: 'qa',
  estimate_opo_hours: 'opo',
};

/** Действующие часы по ролям — без переноса ОПЭ в АН/ПР. */
const roleHours = (r: BacklogItemResponse): Record<PlanRole, number | null> => ({
  analyst: r.estimate_analyst_hours,
  dev: r.estimate_dev_hours,
  qa: r.estimate_qa_hours,
  opo: r.estimate_opo_hours,
});

interface FilterTagProps {
  checked: boolean;
  onChange: (next: boolean) => void;
  icon?: React.ReactNode;
  style?: React.CSSProperties;
  children: React.ReactNode;
}

/** Метка-фильтр над списком. У метки AntD нет роли и фокуса — даём их, как
 *  у флажка: Tab до метки, Enter или пробел переключают. */
function FilterTag({ checked, onChange, ...rest }: FilterTagProps) {
  const a11y: React.HTMLAttributes<HTMLSpanElement> = {
    role: 'checkbox',
    'aria-checked': checked,
    tabIndex: 0,
    onKeyDown: (e) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      e.preventDefault();
      onChange(!checked);
    },
  };
  return <Tag.CheckableTag className="backlog-filter" {...a11y} {...rest}
    icon={checked ? <CheckOutlined aria-hidden /> : rest.icon} checked={checked} onChange={onChange} />;
}

function groupByQuarterLabel(items: BacklogItemResponse[]): [string, BacklogItemResponse[]][] {
  const groups = new Map<string, BacklogItemResponse[]>();
  for (const item of items) {
    const key = item.quarter_label ?? '__none__';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(item);
  }
  return [...groups.entries()].sort(([a], [b]) => {
    if (a === '__none__') return 1;
    if (b === '__none__') return -1;
    return b.localeCompare(a); // newest quarter first
  });
}

export default function BacklogPage() {
  const { notification } = App.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const rawView = searchParams.get('view');
  const view: BacklogView =
    rawView === 'archived' ? 'archived' : rawView === 'active' ? 'active' : 'quarterly';

  const { queryParams, selectedTeams } = useGlobalTeamFilter();
  const { period: { year, quarter } } = useGlobalPeriod();
  const active = useBacklogItems('active', year, quarter, queryParams.teams, queryParams.subgroups);
  const archived = useBacklogItems('archived', year, quarter, queryParams.teams, queryParams.subgroups);
  const quarterly = useBacklogItems('quarterly', year, quarter, queryParams.teams, queryParams.subgroups);

  const jiraSettings = useJiraBaseUrl();
  const jiraBaseUrl = jiraSettings.data?.base_url ?? '';

  const update = useUpdateBacklogItem();
  const del = useDeleteBacklogItem();
  const archive = useArchiveBacklogItem();
  const restore = useRestoreBacklogItem();
  // Отказ сервера («нельзя включить») — его текст в описании.
  const inclusionError = (e: Error) =>
    notification.error({ title: 'Не удалось сохранить', description: e.message || undefined });
  const setIncluded = useSetBacklogIncluded(inclusionError);
  const setProject = useSetProjectIncluded(inclusionError);
  const setPriority = useSetProjectPriority(inclusionError);
  const setPerson = useSetProjectPerson(inclusionError);
  const includedPending = useBacklogIncludedPending();
  const [onlyInPlan, setOnlyInPlan] = useState(false);
  const [onlyDisputed, setOnlyDisputed] = useState(false);
  // Переключатель «Минорные изменения» живёт в адресе, как вкладка.
  const showMinor = searchParams.get('minor') === '1';
  const setShowMinor = (next: boolean) => {
    const params = new URLSearchParams(searchParams);
    if (next) params.set('minor', '1');
    else params.delete('minor');
    setSearchParams(params, { replace: true });
  };
  const refreshFromJiraMut = useRefreshFromJira();
  const syncBlocked = useSyncBlocked();
  const refreshAbortRef = useRef<AbortController | null>(null);
  const [refreshProgress, setRefreshProgress] = useState<BacklogRefreshProgress | null>(null);

  const [manualOpen, setManualOpen] = useState(false);
  const [editing, setEditing] = useState<BacklogItemResponse | null>(null);
  const [linkOpen, setLinkOpen] = useState(false);
  const [linkTarget, setLinkTarget] = useState<BacklogItemResponse | null>(null);
  const [paramsTarget, setParamsTarget] = useState<BacklogItemResponse | null>(null);
  useRegisterHelp('Целевые задачи', backlogHelp);

  const [groupByQuarter, setGroupByQuarter] = useState<boolean>(() => {
    return localStorage.getItem('backlog-archive-group') === 'true';
  });

  const toggleGroupByQuarter = (val: boolean) => {
    setGroupByQuarter(val);
    localStorage.setItem('backlog-archive-group', String(val));
  };

  const qc = useQueryClient();
  const { data: teamRegistry = [] } = useTeamRegistry();
  const [pickedTeam, setPickedTeam] = useState('');
  const [stage, editStage] = useState<Stage | null>(null);
  const stageTeams = selectedTeams.length ? selectedTeams : teamRegistry.map(t => t.name);
  const stageTeam = stageTeams.length === 1 ? stageTeams[0] : stageTeams.includes(pickedTeam) ? pickedTeam : '';
  const stages = useProjectStages(stageTeam, { year, quarter, subgroups: queryParams.subgroups });
  const setSubgroupMut = useSetIssueSubgroup();
  const [savingSubgroupId, setSavingSubgroupId] = useState<string | null>(null);

  // Группы выбранных команд, у которых включено деление. Пусто — колонки нет.
  // Без выбора команды берём все команды с делением.
  const subgroupOptions = useMemo(
    () =>
      teamRegistry
        .filter((t) => t.has_subgroups)
        .filter((t) => selectedTeams.length === 0 || selectedTeams.includes(t.name))
        .flatMap((t) => t.subgroups.map((g) => ({ value: g.id, label: g.name, team: t.name }))),
    [teamRegistry, selectedTeams],
  );

  const sortByPriority = (rows?: BacklogItemResponse[]) =>
    rows?.slice().sort((a, b) => (a.priority ?? 999) - (b.priority ?? 999));

  // BacklogChild с бэка — узкая схема. Маппим в shape BacklogItemResponse,
  // чтобы колонки таблицы (Идея с jira_key, Действия) рендерились так же,
  // как для родительских строк.
  const adaptChildren = (rows?: BacklogItemResponse[], approved = false): BacklogItemResponse[] | undefined =>
    rows?.map((r) => ({
      ...r,
      children: (r.children ?? []).map((c) => ({
        ...c,
        referenceStage: approved ? { kind: c.stage_kind } : undefined,
        project_id: r.project_id,
        jira_key: c.key,
        priority: c.priority ?? null,
        team: c.team ?? null,
        jira_status: c.status ?? null,
        has_parent_in_backlog: true,
        has_children_in_backlog: false,
      })),
    }));

  const activeRows = useMemo(() => groupStages(adaptChildren(active.data), stages.byKey), [active.data, stages.byKey]);
  const archivedRows = useMemo(() => adaptChildren(sortByPriority(archived.data)), [archived.data]);
  const quarterlyRows = useMemo(() => sortByPriority(groupStages(adaptChildren(quarterly.data, true), stages.byKey, true)),
    [quarterly.data, stages.byKey]);
  const [query, setQuery] = useState(() => searchParams.get('q') ?? '');
  const [missingOnly, setMissingOnly] = useState(false);
  const { opoOffNow } = useOpoCutoff();
  const estimateTeam = stageTeams.length === 1 ? stageTeam : '';
  const sectionOptions = estimateTeam ? subgroupOptions : [];
  const selectedGroups = estimateTeam ? queryParams.subgroups?.split(',') ?? [] : [];
  const budget = useTeamEstimate(estimateTeam, view === 'active', opoOffNow, undefined, sectionOptions);
  const summaryId = view === 'active' ? budget.scenarioId : quarterly.data?.[0]?.approved_scenarios?.[0]?.id;
  const summary = useScenarioResourceSummary(summaryId, sectionOptions.length > 0 && view !== 'archived');
  const available = summary.data?.available_by_subgroup_role;
  const activeEstimate = (row: BacklogItemResponse) => visibleGroupHours(budget.apply(row), selectedGroups);
  // Показ результатов квартала выключен — связи этапов со сдачей не запрашиваем.
  const resultsOn = useQuarterResultsEnabled();
  const deliveries = useApprovedDeliveries(resultsOn ? estimateTeam : '', view === 'archived' ? undefined : quarterly.data);
  function deliveryButton(row: BacklogItemResponse) {
    const result = row.jira_key && deliveries.get(row.jira_key);
    if (!result || row.has_parent_in_backlog) return null;
    return <ResultButton key={result.scenarioId + result.allocId} {...result} team={estimateTeam} draft={false} linksOnly />;
  }
  const missing = stages.data?.missing ?? [];
  const isProject = (r: BacklogItemResponse) => !!r.project_priorities || r.id.startsWith('project:') || !!r.children?.length ||
    missing.some(item => item.key === r.jira_key) || (!!r.jira_key && stages.groups.has(r.jira_key));
  const isStage = (r: BacklogItemResponse) => r.has_parent_in_backlog || !!r.parent_context?.project_priorities ||
    (!!r.jira_key && stages.byKey.has(r.jira_key));
  const projectReadOnly = (r: BacklogItemResponse) =>
    isProject(r) && (!estimateTeam || estimateTeam !== r.team);
  const canAssignProject = (r: BacklogItemResponse) =>
    view === 'active' && !!estimateTeam && !!r.jira_key && !r.id.startsWith('project:') &&
    estimateTeam in (r.project_priorities ?? {});
  const peopleHint = (r: BacklogItemResponse) => {
    if (r.current_people) return 'В утверждённой версии нет назначений. Показаны текущие данные';
    if (r.referenceStage) return 'Текущие участники этапа';
    if (view === 'quarterly' && isProject(r)) return 'Участники проекта';
    if (isProject(r)) return canAssignProject(r)
      ? `Назначения команды на ${quarter} квартал ${year} года. Общие для черновиков этого квартала`
      : 'Для назначения выберите одну команду в бэклоге проекта';
    if (r.people_source_key) return 'Если очистить поле, вернётся значение из Delivery ' + r.people_source_key;
  };
  const rowOffPlan = (r: BacklogItemResponse) => isProject(r)
    ? r.project_included === false
    : !isStage(r) && isOffPlan(inPlanRole(r), r.included_in_planning);
  const inPlanRows = activeRows?.filter(r => !isStage(r) && (isProject(r) ? r.project_included : r.included_in_planning));
  const treeRowClass = (r: BacklogItemResponse) =>
    ['backlog-tree', isProject(r) ? 'backlog-project' : '', r.children?.length ? 'backlog-expandable' : '', view === 'active' && rowOffPlan(r) ? 'backlog-row-off-plan' : ''].join(' ');
  const matches = (row: BacklogItemResponse) =>
    [row, ...((row.children ?? []) as unknown as BacklogItemResponse[])].some(item =>
      (item.jira_key + ' ' + item.title).toLowerCase().includes(query.trim().toLowerCase()));
  const activeShown = (() => {
    // Учитываем исключение проекта целиком, даже если спорная оценка есть только у этапа.
    const available = onlyInPlan ? inPlanRows : activeRows;
    const rows = (onlyDisputed ? filterDisputed(available) : available)?.map(activeEstimate);
    if (missingOnly && stageTeam) {
      const keys = new Set(missing.map(item => item.key));
      const found = (rows ?? []).filter(r => keys.has(r.jira_key ?? ''));
      if (!onlyDisputed && !onlyInPlan) {
        for (const item of missing) if (!found.some(r => r.jira_key === item.key)) {
          found.push({id: 'project:' + item.key, jira_key: item.key, title: item.title,
            subgroup_ids: item.subgroup_ids, included_in_planning: true} as BacklogItemResponse);
        }
      }
      return found.filter(matches);
    }
    return rows?.filter(matches);
  })();
  const quarterlyShown = (onlyDisputed ? filterDisputed(quarterlyRows) : quarterlyRows)?.filter(matches)
    .map(row => visibleGroupHours(row, selectedGroups));
  const viewRows = view === 'quarterly' ? quarterlyRows : view === 'active' ? activeRows : undefined;
  const disputedCount = countDisputed(viewRows);

  const { data: employees = [] } = useEmployees();
  const { data: roles = [] } = useRoles();
  const activeEmployees = useMemo(
    () => employees.filter((e) => e.is_active),
    [employees],
  );
  const customers = useMemo(() => customerOptions(employees, viewRows), [employees, viewRows]);

  const visibleRows = view === 'active' ? activeShown : view === 'quarterly' ? quarterlyShown : archivedRows;
  const totalHoursAll = (visibleRows ?? []).reduce((sum, r) => {
    const an = r.estimate_analyst_hours ?? 0;
    const de = r.estimate_dev_hours ?? 0;
    const qa = r.estimate_qa_hours ?? 0;
    const op = r.estimate_opo_hours ?? 0;
    return sum + (r.estimate_hours ?? an + de + qa + op);
  }, 0);

  const openCreate = () => { setEditing(null); setManualOpen(true); };
  const openEdit = (item: BacklogItemResponse) => { setEditing(item); setManualOpen(true); };
  const openLink = (item: BacklogItemResponse) => { setLinkTarget(item); setLinkOpen(true); };
  const openParams = (item: BacklogItemResponse) => setParamsTarget(item);

  const patch = (id: string, data: Parameters<typeof update.mutate>[0]['data']) => {
    update.mutate(
      { id, data },
      { onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }) },
    );
  };

  const changePerson = (row: BacklogItemResponse, field: PersonField, value: string | null) => {
    if (isProject(row)) {
      if (canAssignProject(row) && row.jira_key) {
        setPerson.mutate({ key: row.jira_key, team: estimateTeam, year, quarter, field, value, previous: row[field] ?? null });
      }
    } else {
      patch(row.id, { [field]: value });
    }
  };

  // Ключи задач открытой вкладки — их обновляет кнопка «Обновить видимые».
  // Вместо нескольких тысяч задач в Jira уходит ровно то, что на экране.
  const visibleJiraKeys = () => {
    const rows = visibleRows;
    type KeyedRow = { jira_key?: string | null; children?: KeyedRow[] };
    const collect = (list: KeyedRow[]): string[] =>
      list.flatMap((r) => [
        ...(r.jira_key ? [r.jira_key] : []),
        ...collect(r.children ?? []),
      ]);
    return Array.from(new Set(collect((rows ?? []) as KeyedRow[])));
  };

  const handleRefreshFromJira = (keys?: string[]) => {
    const ctl = new AbortController();
    refreshAbortRef.current = ctl;
    setRefreshProgress(null);
    refreshFromJiraMut.mutate(
      { onProgress: (e) => setRefreshProgress(e), signal: ctl.signal, keys },
      {
        onSuccess: (res) => (res.jira_unavailable
          ? notification.warning({ title: 'Jira не подключена — обновлены только данные сервиса' })
          : notification.success({ title: 'Данные обновлены из Jira' })),
        onError: (e) => {
          if ((e as Error).name === 'AbortError') return;
          notification.error({ title: 'Ошибка', description: (e as Error).message });
        },
        onSettled: () => {
          refreshAbortRef.current = null;
          setRefreshProgress(null);
        },
      },
    );
  };

  const cancelRefresh = () => refreshAbortRef.current?.abort();

  const readOnlyPeople = (r: BacklogItemResponse) => r.referenceStage || (isProject(r) && !canAssignProject(r));
  const person = (r: BacklogItemResponse, field: 'assignee_display_name' | 'developer_display_name' | 'customer') =>
    <span className="backlog-person" title={peopleHint(r)}>{(r.current_people ?? r)[field] ?? '—'}</span>;

  const baseColumns = (editable: boolean, approved = false) => [
    {
      title: 'Проект и этапы', dataIndex: 'title', width: approved ? 270 : 380, className: 'backlog-name', fixed: 'left' as const,
      render: (v: string, r: BacklogItemResponse) => (
        <div className="backlog-name-wrap">
        {r.children?.length ? (() => {
          const open = !collapsedKeys.has(r.id);
          return (
            <button type="button" className="backlog-arrow" aria-expanded={open}
              aria-label={(open ? 'Свернуть ' : 'Развернуть ') + (r.jira_key ?? r.title)}
              onClick={e => { e.stopPropagation(); setOpen([r.id], !open); }}>
              <RightOutlined rotate={open ? 90 : 0} />
            </button>
          );
        })() : isProject(r) && <span className="backlog-arrow-gap" />}
        <Space orientation="vertical" size={3}>
          <Typography.Text className="backlog-title" title={v}>
            {isProject(r) && <span className="backlog-project-label">Проект</span>}
            {v}
          </Typography.Text>
          {r.parent_context && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              в составе {r.parent_context.key}
              {r.parent_context.team ? ` · ${r.parent_context.team}` : ''}
              {r.parent_context.is_multi_team && (
                <Tag color="gold" style={{ marginLeft: 6 }}>мультикоманда</Tag>
              )}
            </Typography.Text>
          )}
          <Space size={7} wrap className="backlog-meta">
            {r.jira_key && (
              jiraBaseUrl
                ? (
                  <Typography.Link
                    href={`${jiraBaseUrl}/browse/${r.jira_key}`}
                    target="_blank"
                    rel="noreferrer"
                    style={{ fontSize: 12 }}
                  >
                    {r.jira_key}
                  </Typography.Link>
                )
                : <Typography.Text type="secondary" style={{ fontSize: 12 }}>{r.jira_key}</Typography.Text>
            )}
            {r.children?.length ? (
              <span className="backlog-count">· {r.children.length} {plural(r.children.length, 'этап', 'этапа', 'этапов')}</span>
            ) : (r.id.startsWith('project:') || missing.some(item => item.key === r.jira_key)) && (
              <span className="backlog-missing" title="У команды пока нет этапа в Jira">Без этапов</span>
            )}
            {r.current_people && <span className="backlog-count" title={peopleHint(r)}>
              {r.current_people.people_source_key === r.jira_key
                ? 'По карточке проекта' : 'По этапу ' + r.current_people.people_source_key}
            </span>}
            {editable && budget.button(r)}
            {(editable || approved) && projectGroupIds(r).length > 1 && r.estimate_hours != null &&
              !r.id.startsWith('project:') && !hasGroupSplit(r) &&
              <span className="backlog-missing" title="Показаны все часы команды. Распределения между группами нет">
                Общая оценка без разбивки
              </span>}
            {(editable || approved) && deliveryButton(r)}
            {editable && estimateTeam && r.id.startsWith('project:') && !r.children?.length &&
              <ContextProject team={estimateTeam} issueKey={r.jira_key ?? ''} />}
            {r.has_parent_in_backlog && selectedTeams.length !== 1 && r.team && <span className="backlog-count">{r.team}</span>}
            {r.project_priorities && Object.keys(r.project_priorities).length > 1 &&
              Object.entries(r.project_priorities).map(([name, rank]) => (
                <Tag key={name}>{name} · {rank ?? '—'}</Tag>
              ))}
            {r.is_service_epic && !isStage(r) && (
              <Tooltip title="Исследовательская работа команды">
                <Tag color="geekblue" style={{ marginInlineEnd: 0 }}>Дискавери</Tag>
              </Tooltip>
            )}
            {r.is_multi_team && (
              <Tooltip title={`Работают несколько команд: ${(r.participating_teams ?? []).join(', ')}. Каждая команда планирует свою часть проекта.`}>
                <Tag color="gold" style={{ marginInlineEnd: 0 }}>мультикоманда</Tag>
              </Tooltip>
            )}
            {r.multi_team_progress && <MultiTeamProgressTag progress={r.multi_team_progress} />}
            {/* Все спорные роли задачи — и ОПЭ, чья ячейка после отсечки скрыта. */}
            {r.issue_id && !projectReadOnly(r) && hasDispute(r) && (
              <EstimateDisputePopover
                issueId={r.issue_id}
                jiraKey={r.jira_key}
                roles={r.disputed_roles ?? []}
                candidates={r.estimate_candidates ?? {}}
                current={roleHours(r)}
                ariaLabel={`Спорная оценка: ${r.jira_key ?? r.title}`}
              >
                <Tag
                  color="warning"
                  title="Оценки в полях Jira расходятся — нажмите, чтобы выбрать"
                  style={{ marginInlineEnd: 0 }}
                >
                  спорно
                </Tag>
              </EstimateDisputePopover>
            )}
          </Space>
        </Space>
        </div>
      ),
    },
    {
      title: 'Приоритет', dataIndex: 'priority', className: 'backlog-priority', width: approved ? 90 : 104, align: 'center' as const, fixed: 'left' as const,
      onHeaderCell: () => ({ 'data-tour': 'backlog-col-prio' } as HTMLAttributes<HTMLElement>),
      render: (v: number | null, r: BacklogItemResponse) => {
        if (isStage(r)) return null;
        const project = isProject(r);
        const ranks = r.project_priorities ?? {};
        if (project && (!estimateTeam || !(estimateTeam in ranks) || !r.jira_key)) {
          return <Tooltip title="Выберите одну команду, участвующую в проекте">
            <strong>{Object.keys(ranks).length > 1 ? 'По командам' : v ?? '—'}</strong>
          </Tooltip>;
        }
        if (!editable) return <span>{v ?? '—'}</span>;
        return (
          <InputNumber
            aria-label={'Приоритет ' + (r.jira_key ?? r.title)}
            title={project ? `Приоритет команды на ${quarter} квартал ${year} года. 1 — самый высокий` : '1 — самый высокий'}
            key={String(v)}
            size="small"
            min={1}
            max={10}
            precision={0}
            value={v ?? null}
            placeholder="—"
            changeOnBlur={false}
            style={{ width: 50 }}
            onPressEnter={event => (event.target as HTMLInputElement).blur()}
            onBlur={(event) => {
              const raw = event.currentTarget.value.trim();
              const next = raw === '' ? null : Number(raw);
              if (next === (v ?? null)) return;
              if (next != null && (!Number.isInteger(next) || next < 1 || next > 10)) {
                notification.error({ title: 'Укажите приоритет от 1 до 10 или очистите поле' });
                return;
              }
              if (project && r.jira_key) {
                setPriority.mutate({ key: r.jira_key, team: estimateTeam, year, quarter, priority: next, previous: v ?? null });
              } else {
                patch(r.id, { priority: next });
              }
            }}
          />
        );
      },
    },
    ...(stageTeam || approved ? [{
      title: 'Тип этапа', key: 'stage', width: approved ? 94 : 136,
      render: (_: unknown, r: BacklogItemResponse) => {
        if (r.referenceStage) return r.referenceStage.kind
          ? <Tag color={r.referenceStage.kind === 'discovery' ? 'purple' : 'cyan'}>{stageLabels[r.referenceStage.kind]}</Tag>
          : '—';
        const item = r.jira_key && stages.byKey.get(r.jira_key);
        if (!item) return null;
        return <Button type="link" className="backlog-kind" style={{ padding: 0, height: 'auto', display: 'block' }}
          onClick={() => editStage(item)}>
          {item.kind ? <Tag color={item.kind === 'discovery' ? 'purple' : item.kind === 'delivery' ? 'cyan' : 'default'}>{stageLabels[item.kind]}</Tag> : 'Указать тип'}
          {item.peer && <div>↔ {item.peer}</div>}
        </Button>;
      },
    }] : []),
    {
      title: 'Аналитик',
      key: 'assignee',
      width: approved ? 104 : 140,
      render: (_: unknown, r: BacklogItemResponse) => {
        if (readOnlyPeople(r) || (!isProject(r) && r.issue_id && !isStage(r))) {
          return person(r, 'assignee_display_name');
        }
        return (
          <Select
            aria-label={'Аналитик ' + (r.jira_key ?? r.title)}
            title={peopleHint(r)}
            size="small"
            allowClear
            variant="borderless"
            value={r.assignee_employee_id ?? (isProject(r) ? r.assignee_display_name : null) ?? undefined}
            placeholder={r.assignee_display_name ?? '—'}
            labelRender={({ label }) => r.assignee_display_name ?? label}
            style={{ width: '100%', fontSize: 12 }}
            showSearch={{ optionFilterProp: 'label' }}
            // Один человек — одна фаза: разработчик задачи здесь неактивен.
            options={activeEmployees.map((e) =>
              e.id === r.developer_employee_id
                ? { label: `${e.display_name} — уже разработчик этой задачи`, value: e.id, disabled: true }
                : { label: e.display_name, value: e.id },
            )}
            onChange={(val) => changePerson(r, 'assignee_employee_id', val ?? null)}
          />
        );
      },
    },
    {
      title: 'Разработчик',
      key: 'developer',
      width: approved ? 110 : 140,
      render: (_: unknown, r: BacklogItemResponse) => readOnlyPeople(r) ? (
        person(r, 'developer_display_name')
      ) : (
        <Select
          aria-label={'Разработчик ' + (r.jira_key ?? r.title)}
          title={peopleHint(r)}
          size="small"
          allowClear
          variant="borderless"
          value={r.developer_employee_id ?? undefined}
          placeholder={r.developer_display_name ?? '—'}
          style={{ width: '100%', fontSize: 12 }}
          showSearch={{ optionFilterProp: 'label' }}
          options={activeEmployees.map((e) =>
            e.id === r.assignee_employee_id
              ? { label: `${e.display_name} — уже аналитик этой задачи`, value: e.id, disabled: true }
              : { label: e.display_name, value: e.id },
          )}
          // В закрытом поле — имя с сервера: неактивного сотрудника нет в списке.
          labelRender={({ label }) => r.developer_display_name ?? label}
          onChange={(val) => changePerson(r, 'developer_employee_id', val ?? null)}
        />
      ),
    },
    {
      title: 'Заказчик',
      key: 'customer',
      width: approved ? 104 : 120,
      render: (_: unknown, r: BacklogItemResponse) => {
        if (readOnlyPeople(r) || (!isProject(r) && !editable && r.issue_id && !isStage(r))) {
          return person(r, 'customer');
        }
        return (
          <CustomerSelect
            label={r.jira_key ?? r.title}
            title={peopleHint(r)}
            value={r.customer}
            options={customers}
            onChange={next => changePerson(r, 'customer', next)}
          />
        );
      },
    },
    ...(subgroupOptions.length > 0 ? [{
      title: 'Группа',
      key: 'subgroup',
      width: 154,
      render: (_: unknown, r: BacklogItemResponse) => {
        if (isProject(r) && r.jira_key) {
          const ids = projectGroupIds(r);
          if (!estimateTeam && !ids.length && r.subgroup_ids == null) return '—';
          return <ProjectGroups key={JSON.stringify([estimateTeam, year, quarter, r.jira_key])} projectKey={r.jira_key}
            ids={ids} options={subgroupOptions} team={estimateTeam} year={year} quarter={quarter}
            hours={hasGroupSplit(r) ? r.subgroup_hours : undefined}
            editable={editable && !!estimateTeam && (estimateTeam in (r.project_priorities ?? {}) ||
              missing.some(m => m.key === r.jira_key))} />;
        }
        const options = subgroupOptions.filter(option => option.team === r.team);
        if (approved || !options.length) return <span className="backlog-person">
          {subgroupOptions.find(g => g.value === r.subgroup_id)?.label ?? '—'}
        </span>;
        if (!r.issue_id) return <span style={{ color: 'var(--text-muted, #8faec8)' }}>—</span>;
        const assigned = r.assigned_subgroup_id ?? null;
        const source = r.subgroup_source;
        const hint =
          source === 'inherited'
            ? 'Унаследовано от родителя'
            : source === 'guess'
              ? 'Предположение по исполнителю'
              : undefined;
        return (
          <Tooltip title={hint}>
            <div onClick={(e) => e.stopPropagation()}>
              <Select
                allowClear
                size="small"
                variant="borderless"
                style={{ width: '100%', fontSize: 12, opacity: assigned ? 1 : 0.65 }}
                placeholder="Группа"
                value={r.subgroup_id ?? undefined}
                options={options}
                loading={savingSubgroupId === r.id}
                onChange={(next: string | null) => {
                  setSavingSubgroupId(r.id);
                  setSubgroupMut.mutate(
                    { issueId: r.issue_id as string, subgroupId: next ?? null },
                    {
                      // Изменился и отбор проектов/этапов, поэтому перечитываем состав с сервера.
                      onSuccess: () => qc.invalidateQueries({ queryKey: ['backlog'] }),
                      onError: inclusionError,
                      onSettled: () => setSavingSubgroupId(null),
                    },
                  );
                }}
              />
            </div>
          </Tooltip>
        );
      },
    }] : []),
    {
      title: 'Статус', dataIndex: 'jira_status', width: approved ? 114 : 150,
      className: approved ? 'backlog-approved-status' : undefined,
      sorter: (a: BacklogItemResponse, b: BacklogItemResponse) => {
        const ta = a.jira_status_changed_at ? new Date(a.jira_status_changed_at).getTime() : 0;
        const tb = b.jira_status_changed_at ? new Date(b.jira_status_changed_at).getTime() : 0;
        return ta - tb;
      },
      render: (_: unknown, r: BacklogItemResponse) => {
        if (!r.jira_status) return <span style={{ color: 'var(--text-muted, #8faec8)' }}>—</span>;
        const days = daysSince(r.jira_status_changed_at);
        let ageColor: string = DARK_THEME.textMuted;
        if (days !== null) {
          if (days >= 365) ageColor = '#ff7875';
          else if (days >= 180) ageColor = DARK_THEME.yellow;
        }
        return (
          <Space orientation="vertical" size={0} style={{ lineHeight: 1.1 }}>
            <Tag color={statusTagColor(r.jira_status, r.jira_status_category)} style={{ marginInlineEnd: 0 }}>
              {r.jira_status}
            </Tag>
            {r.jira_status_changed_at && (
              <Tooltip title={formatDateOnly(r.jira_status_changed_at)}>
                <span style={{ fontSize: 11, color: ageColor }}>
                  {days !== null ? `${days} д назад` : '—'}
                </span>
              </Tooltip>
            )}
          </Space>
        );
      },
    },
    {
      title: opoOffNow ? 'АН / ПР / ТС' : 'АН / ПР / ТС / ОПЭ',
      key: 'roles', className: 'backlog-hours',
      width: opoOffNow ? 210 : approved ? 264 : 280,
      onHeaderCell: () => ({ 'data-tour': 'backlog-col-roles' } as HTMLAttributes<HTMLElement>),
      render: (_: unknown, r: BacklogItemResponse) => {
        if (budget.missing(r)) return <Typography.Text type="secondary">Нет оценки на квартал</Typography.Text>;
        const raw = rowHours(r);
        // С квартала отсечки часы ОПЭ показываем внутри АН и ПР.
        const eff = opoOffNow ? foldOpo(raw, r.opo_analyst_ratio) : raw;
        const an = eff.analyst;
        const de = eff.dev;
        const qa = eff.qa;
        const op = eff.opo;
        const total = r.estimate_hours ?? raw.analyst + raw.dev + raw.qa + raw.opo;
        const isEditable = editable && !r.issue_id && !r.id.startsWith('project:');

        // Правка часов при выключенном ОПЭ окончательно переносит его часы
        // в АН/ПР: иначе введённое значение (уже с долей ОПЭ) задвоилось бы.
        const patchHours = (
          field: 'estimate_analyst_hours' | 'estimate_dev_hours' | 'estimate_qa_hours' | 'estimate_opo_hours',
          next: number | null,
        ) => {
          if (opoOffNow && raw.opo > 0) {
            patch(r.id, {
              estimate_analyst_hours: an,
              estimate_dev_hours: de,
              estimate_qa_hours: qa,
              estimate_opo_hours: 0,
              [field]: next,
            });
            return;
          }
          patch(r.id, { [field]: next });
        };

        const makeCell = (
          label: string,
          hours: number,
          field: 'estimate_analyst_hours' | 'estimate_dev_hours' | 'estimate_qa_hours' | 'estimate_opo_hours',
          color: string,
          involvement?: number | null,
          durationDays?: number | null,
        ) => {
          const role = FIELD_ROLE[field];
          const disputed = !!r.issue_id && !projectReadOnly(r) && (r.disputed_roles ?? []).includes(role);
          const cellProps = { label, hours, total, color, involvement, durationDays, disputed };
          if (disputed && r.issue_id) {
            return (
              <EstimateDisputePopover
                key={field}
                issueId={r.issue_id}
                jiraKey={r.jira_key}
                roles={[role]}
                candidates={r.estimate_candidates ?? {}}
                current={roleHours(r)}
                ariaLabel={`${label}: оценки в Jira расходятся, выбрать значение`}
                triggerStyle={{ flex: 1, display: 'flex' }}
              >
                {(open) => <BacklogRoleCell {...cellProps} tooltipHidden={open} />}
              </EstimateDisputePopover>
            );
          }
          const cell = <BacklogRoleCell {...cellProps} />;
          if (!isEditable) return cell;
          return (
            <Popover
              key={field}
              trigger="click"
              content={
                <InputNumber
                  autoFocus
                  min={0}
                  defaultValue={hours || undefined}
                  size="small"
                  style={{ width: 100 }}
                  onBlur={(e) => {
                    const raw = e.currentTarget.value.trim();
                    const next = raw === '' ? null : Number(raw);
                    if (next !== hours) {
                      patchHours(field, next);
                    }
                  }}
                  onPressEnter={(e) => {
                    const raw = (e.target as HTMLInputElement).value.trim();
                    const next = raw === '' ? null : Number(raw);
                    if (next !== hours) {
                      patchHours(field, next);
                    }
                  }}
                />
              }
            >
              <span style={{ cursor: 'pointer' }}>{cell}</span>
            </Popover>
          );
        };

        return (
          <div style={{ display: 'flex', gap: 4 }}>
            {makeCell('АН', an, 'estimate_analyst_hours', getRoleColor(roles, 'analyst'), r.involvement_analyst, r.duration_analyst_days)}
            {makeCell('ПР', de, 'estimate_dev_hours', getRoleColor(roles, 'dev'), r.involvement_dev, r.duration_dev_days)}
            {makeCell('ТС', qa, 'estimate_qa_hours', getRoleColor(roles, 'qa'), r.involvement_qa, r.duration_qa_days)}
            {!opoOffNow && makeCell('ОПЭ', op, 'estimate_opo_hours', OPO_COLOR, r.involvement_launch, r.duration_launch_days)}
          </div>
        );
      },
    },
    {
      title: 'ОПЭ→АН', dataIndex: 'opo_analyst_ratio', width: approved ? 76 : 90,
      hidden: opoOffNow,
      render: (v: number | null, r: BacklogItemResponse) => {
        if (!editable || projectReadOnly(r)) {
          return <span style={{ color: 'var(--text-muted, #8faec8)' }}>{v ?? '—'}</span>;
        }
        return (
          <Tooltip title="Какая часть часов ОПЭ идёт на аналитика (остальное — на ПР)">
            <InputNumber
              size="small"
              min={0}
              max={1}
              step={0.05}
              value={v ?? 0.5}
              variant="borderless"
              style={{ width: 75 }}
              onBlur={(e) => {
                const raw = e.currentTarget.value.trim();
                const next = raw === '' ? null : Number(raw);
                if (next === v) return;
                patch(r.id, { opo_analyst_ratio: next as number });
              }}
            />
          </Tooltip>
        );
      },
    },
    {
      title: 'Всего, ч',
      key: 'total_hours', className: 'backlog-hours',
      width: approved ? 82 : 90,
      align: 'right' as const,
      render: (_: unknown, r: BacklogItemResponse) => {
        if (budget.missing(r)) return '—';
        const an = r.estimate_analyst_hours ?? 0;
        const de = r.estimate_dev_hours ?? 0;
        const qa = r.estimate_qa_hours ?? 0;
        const op = r.estimate_opo_hours ?? 0;
        const total = r.estimate_hours ?? an + de + qa + op;
        const pct = totalHoursAll > 0 ? Math.round((total / totalHoursAll) * 100) : 0;
        return (
          <div style={{ textAlign: 'right' }}>
            <span style={{ fontFamily: 'monospace', fontSize: 14, fontWeight: 700, color: 'var(--text, #e8f4f8)' }}>
              {total.toLocaleString('ru-RU',{maximumFractionDigits:2})} ч
            </span>
            {!!selectedGroups.length && hasGroupSplit(r) && projectGroupIds(r).some(id => !selectedGroups.includes(id)) &&
              <div className="backlog-person">По фильтру</div>}
            {totalHoursAll > 0 && !r.has_parent_in_backlog && (
              <div style={{ fontSize: 10, color: 'var(--text-muted, #4a6a80)', marginTop: 1 }}>
                {pct}% оценок
              </div>
            )}
          </div>
        );
      },
    },
  ];

  const actionsActive = (r: BacklogItemResponse) => (
    <Space size={4}>
      {r.jira_key && (
        <Tooltip title="Открыть страницу проекта">
          <Button
            icon={<ArrowRightOutlined />}
            size="small"
            onClick={() => navigate(`/projects/${encodeURIComponent(r.jira_key!)}`)}
          />
        </Tooltip>
      )}
      {!r.issue_id && (
        <>
          <Tooltip title="Связать с Jira">
            <Button icon={<LinkOutlined />} size="small" onClick={() => openLink(r)} data-tour="backlog-link-jira" />
          </Tooltip>
          <Tooltip title="Редактировать">
            <Button icon={<EditOutlined />} size="small" onClick={() => openEdit(r)} />
          </Tooltip>
        </>
      )}
      <Tooltip title="Параметры планирования">
        <Button icon={<SettingOutlined />} size="small" onClick={() => openParams(r)} data-tour="backlog-gear" />
      </Tooltip>
      {!projectReadOnly(r) && <>
      <Popconfirm
        title="Убрать из активного бэклога?"
        description={isProject(r)
          ? 'Проект уйдёт в архив у всех команд. Для исключения только у своей команды выключите «В план».'
          : 'Инициатива попадёт в раздел «Архив». Связь с Jira сохраняется.'}
        onConfirm={() => archive.mutate(r.id, {
          onSuccess: () => notification.success({ title: 'Архивировано' }),
          onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }),
        })}
      >
        <Tooltip title="Архивировать">
          <Button icon={<InboxOutlined />} size="small" data-tour="backlog-archive" />
        </Tooltip>
      </Popconfirm>
      {!r.issue_id && <Popconfirm
        title="Удалить идею?"
        description="Элемент будет убран из всех черновиков сценариев."
        onConfirm={() => del.mutate(r.id, {
          onSuccess: (res) => {
            if (res.affected_scenarios.length > 0) {
              notification.success({
                title: 'Удалено',
                description:
                  `Убрано из ${res.affected_scenarios.length} ${plural(res.affected_scenarios.length, 'сценария', 'сценариев', 'сценариев')}: ` +
                  res.affected_scenarios.map((s) => s.name).join(', '),
              });
            }
          },
          onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }),
        })}
      >
        <Button icon={<DeleteOutlined />} size="small" danger />
      </Popconfirm>}
      </>}
    </Space>
  );

  const actionsArchived = (r: BacklogItemResponse) => (
    <Space size={4}>
      {r.archived_by_status ? (
        <Tooltip title="Задача закрыта или отменена в Jira — вернуть её в бэклог нельзя">
          <Button icon={<UndoOutlined />} size="small" disabled />
        </Tooltip>
      ) : (
      <Popconfirm
        title="Вернуть в активный бэклог?"
        onConfirm={() => restore.mutate(r.id, {
          onSuccess: () => notification.success({ title: 'Восстановлено' }),
          onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }),
        })}
      >
        <Tooltip title="Восстановить">
          <Button icon={<UndoOutlined />} size="small" data-tour="backlog-restore" />
        </Tooltip>
      </Popconfirm>
      )}
      {!r.issue_id && (
        <Tooltip title="Редактировать">
          <Button icon={<EditOutlined />} size="small" onClick={() => openEdit(r)} />
        </Tooltip>
      )}
      <Tooltip title="Параметры планирования">
        <Button icon={<SettingOutlined />} size="small" onClick={() => openParams(r)} data-tour="backlog-gear" />
      </Tooltip>
      {!r.issue_id && <Popconfirm
        title="Удалить идею?"
        onConfirm={() => del.mutate(r.id, {
          onSuccess: () => notification.success({ title: 'Удалено' }),
          onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }),
        })}
      >
        <Button icon={<DeleteOutlined />} size="small" danger />
      </Popconfirm>}
    </Space>
  );

  const inPlanColumn = {
    title: 'В план',
    key: 'in_plan',
    width: 80,
    align: 'center' as const,
    className: 'backlog-in-plan-cell',
    onHeaderCell: () => ({ 'data-tour': 'backlog-col-inplan' } as HTMLAttributes<HTMLElement>),
    render: (_: unknown, r: BacklogItemResponse) => {
      if (isStage(r)) return null;
      const label = `В план: ${r.jira_key ?? r.title}`;
      if (!isProject(r)) return (
        <InPlanSwitch
          size="small"
          role={inPlanRole(r)}
          checked={r.included_in_planning}
          loading={includedPending.has(r.id)}
          ariaLabel={label}
          onChange={(val) => setIncluded.mutate({ id: r.id, included: val })}
        />
      );
      const key = r.jira_key;
      if (!estimateTeam || !key || r.project_included == null) {
        const reason = !estimateTeam ? 'Выберите одну команду в шапке' : 'В бэклоге нет доступной строки проекта';
        return <Tooltip title={reason}><span aria-label={reason}>—</span></Tooltip>;
      }
      const included = r.project_included;
      const change = () => setProject.mutate({ key, team: estimateTeam, included: !included });
      const hint = included
        ? 'Проект в подборе команды. Выключите, если работы закончены.'
        : 'Вернуть проект в подбор команды. Отметьте его в нужном сценарии.';
      const toggle = <Switch size="small" checked={included} aria-label={label} aria-description={hint}
        disabled={setProject.isPending} loading={setProject.isPending && setProject.variables?.key === key}
        onChange={included ? undefined : change} />;
      return (
        <Tooltip title={hint}>
          <span>
            {included ? (
              <Popconfirm
                title={'Убрать ' + key + ' из подбора и всех черновиков команды «' + estimateTeam + '»?'}
                description="Отметки в черновиках снимутся. Оценки и утверждённые планы сохранятся."
                okText="Исключить" cancelText="Отмена" onConfirm={change}
              >
                {toggle}
              </Popconfirm>
            ) : toggle}
          </span>
        </Tooltip>
      );
    },
  };

  const quarterlyColumns = projectColumns([
    ...baseColumns(false, true),
    {
      title: 'Цели',
      dataIndex: 'goals',
      key: 'goals',
      width: 76,
      sorter: (a: BacklogItemResponse, b: BacklogItemResponse) =>
        (a.goals ?? '').localeCompare(b.goals ?? ''),
      render: (v: string | null) => {
        if (!v) return <span style={{ color: 'var(--text-muted, #4a6a80)' }}>—</span>;
        return (
          <Space size={4} wrap>
            {v.split(',').map((s) => s.trim()).filter(Boolean).map((tag) => (
              <Tag key={tag} color="purple" style={{ marginInlineEnd: 0 }}>{tag}</Tag>
            ))}
          </Space>
        );
      },
    },
    {
      title: 'Сценарий',
      key: 'scenario',
      width: 106,
      render: (_: unknown, r: BacklogItemResponse) => {
        if (!r.approved_scenarios?.length)
          return <span style={{ color: 'var(--text-muted, #8faec8)' }}>—</span>;
        return (
          <div className="backlog-scenarios">
            {r.approved_scenarios.map((s) => (
              <Tag key={s.id} color="cyan" style={{ marginInlineEnd: 0 }}>
                {s.name}
              </Tag>
            ))}
          </div>
        );
      },
    },
    {
      title: 'Действия',
      key: 'actions',
      width: 86,
      fixed: 'right' as const,
      render: (_: unknown, r: BacklogItemResponse) => (
        <Tooltip title="Параметры планирования">
          <Button icon={<SettingOutlined />} size="small" onClick={() => openParams(r)} data-tour="backlog-gear" />
        </Tooltip>
      ),
    },
  ]);

  // Раскрытие дерева RFA → дочки. Данные приходят асинхронно, поэтому список
  // раскрытых строк считаем при отрисовке, а не эффектом после неё: по умолчанию
  // раскрыты все родители, а те, что пользователь схлопнул руками, остаются
  // закрытыми и после обновления данных.
  const [collapsedKeys, setCollapsedKeys] = useState<Set<React.Key>>(new Set());
  const parentKeys = (visibleRows ?? []).filter(r => r.children?.length).map(r => r.id);
  const expandedKeys = parentKeys.filter(id => !collapsedKeys.has(id));
  const setOpen = (ids: string[], open: boolean) => setCollapsedKeys(previous => {
    const next = new Set(previous);
    for (const id of ids) {
      if (open) next.delete(id);
      else next.add(id);
    }
    return next;
  });
  const treeRow = (record: BacklogItemResponse): HTMLAttributes<HTMLElement> => {
    if (!record.children?.length) return {};
    return {
      onClick: event => {
        // Только свободное место ячейки. Вложенные поля, кнопки и ссылки обрабатывают нажатие сами.
        if (!(event.target instanceof HTMLTableCellElement) || event.target.parentElement !== event.currentTarget) return;
        if (window.getSelection()?.type === 'Range') return;
        setOpen([record.id], collapsedKeys.has(record.id));
      },
    };
  };
  const nestedExpandable = {
    expandedRowKeys: expandedKeys,
    indentSize: 0,
    // Стрелка рисуется в ячейке названия, рядом с проектом.
    expandIcon: () => null,
    columnWidth: 0,
  };

  // Ширина прокрутки = сумма ширин видимых колонок + колонка раскрытия дерева.
  // Если задать меньше суммы, таблица отнимает место у колонок и «Идея»
  // схлопывается до нуля — названия идут по букве в столбик.
  const scrollX = (cols: { width?: number | string; hidden?: boolean }[]) => ({
    x: cols.reduce((sum, c) => sum + (!c.hidden && typeof c.width === 'number' ? c.width : 0), nestedExpandable.columnWidth),
  });

  const table = (rows: BacklogItemResponse[] | undefined, props: TableProps<BacklogItemResponse>) => (
    <BacklogGroupSections rows={rows} options={sectionOptions} available={available} opoOff={opoOffNow}>
      {items => <Table<BacklogItemResponse>
        dataSource={items}
        rowKey="id"
        size="small"
        pagination={false}
        rowClassName={treeRowClass} onRow={treeRow}
        expandable={nestedExpandable}
        {...props}
      />}
    </BacklogGroupSections>
  );
  const quarterlyTable = table(quarterlyShown, {
    columns: quarterlyColumns, loading: quarterly.isLoading, scroll: scrollX(quarterlyColumns),
    locale: { emptyText: quarterly.isError ? 'Не удалось загрузить план' : 'Нет утверждённых задач за выбранный квартал' },
  });

  const activeColumns = projectColumns([
    ...baseColumns(true),
    inPlanColumn,
    { title: 'Действия', width: 164, fixed: 'right' as const, render: (_: unknown, r: BacklogItemResponse) => actionsActive(r) },
  ]);

  const activeTable = table(activeShown, {
    columns: activeColumns, loading: active.isLoading, scroll: scrollX(activeColumns),
  });

  const archiveColumns = [
    ...baseColumns(false),
    {
      title: 'Квартал',
      key: 'quarter_label',
      width: 110,
      sorter: (a: BacklogItemResponse, b: BacklogItemResponse) => {
        if (!a.quarter_label && !b.quarter_label) return 0;
        if (!a.quarter_label) return 1;
        if (!b.quarter_label) return -1;
        return a.quarter_label.localeCompare(b.quarter_label);
      },
      defaultSortOrder: 'descend' as const,
      render: (_: unknown, r: BacklogItemResponse) =>
        r.quarter_label
          ? <Tag color="purple" style={{ marginInlineEnd: 0 }}>{r.quarter_label}</Tag>
          : <span style={{ color: 'var(--text-muted, #4a6a80)' }}>—</span>,
    },
    { title: 'Действия', width: 160, fixed: 'right' as const, render: (_: unknown, r: BacklogItemResponse) => actionsArchived(r) },
  ];

  const archivedTable = (
    <div>
      <Button
        size="small"
        type={groupByQuarter ? 'primary' : 'default'}
        onClick={() => toggleGroupByQuarter(!groupByQuarter)}
        style={{ marginBottom: 8 }}
      >
        {groupByQuarter ? 'Сгруппировано по кварталам' : 'Группировать по кварталам'}
      </Button>
      {groupByQuarter ? (
        groupByQuarterLabel(archivedRows ?? []).map(([key, rows]) => (
          <div key={key} style={{ marginBottom: 16 }}>
            <div style={{
              display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8,
              padding: '6px 0', borderBottom: '1px solid var(--hairline, rgba(255,255,255,0.06))',
            }}>
              {key === '__none__'
                ? <span style={{ color: 'var(--text-muted, #4a6a80)', fontWeight: 600 }}>Без квартала</span>
                : <Tag color="purple">{key}</Tag>
              }
              <span style={{ fontSize: 12, color: 'var(--text-muted, #4a6a80)' }}>{rows.length} {rows.length === 1 ? 'задача' : 'задач'}</span>
            </div>
            {table(rows, { columns: archiveColumns, loading: archived.isLoading, scroll: scrollX(archiveColumns) })}
          </div>
        ))
      ) : table(archivedRows, {
        columns: archiveColumns, loading: archived.isLoading, pagination: { pageSize: 50 }, scroll: scrollX(archiveColumns),
      })}
    </div>
  );

  return (
    <Space orientation="vertical" size="large" style={{ width: '100%' }}>
      <PageHeader
        eyebrow="Планирование"
        title="Целевые задачи"
        subtitle={view==='active' ? (estimateTeam ? budget.context+' · Часы, приоритет и участники за выбранный квартал' : 'Для оценки проекта выберите одну команду') : view === 'quarterly' ? 'Часы по утверждённым версиям · ' + year + ' · Q' + quarter : 'Завершённые, отменённые и архивированные задачи' }
        actions={
          <Space>
            {view === 'active' && estimateTeam && <ProjectOffers key={estimateTeam} team={estimateTeam} />}
            <StageManager team={stageTeam} teams={stageTeams} data={stages} onTeam={setPickedTeam} onEdit={editStage} />
            {stage && stages.byKey.has(stage.key) && <StageEditor row={stage} team={stageTeam} data={stages} close={() => editStage(null)} />}
            {refreshFromJiraMut.isPending ? (
              <Space size="small">
                {refreshProgress && refreshProgress.total > 0 && (
                  <Progress
                    type="circle"
                    size={28}
                    percent={Math.round((refreshProgress.matched / refreshProgress.total) * 100)}
                  />
                )}
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {refreshProgress
                    ? `Jira: ${refreshProgress.matched}/${refreshProgress.total}`
                    : 'Обновление…'}
                </Typography.Text>
                <Button danger icon={<CloseOutlined />} onClick={cancelRefresh}>
                  Прервать
                </Button>
              </Space>
            ) : (
              <Space size="small">
                <Button
                  icon={<ReloadOutlined />}
                  onClick={() => handleRefreshFromJira()}
                  disabled={syncBlocked}
                  title={syncBlocked ? SYNC_BLOCKED_TEXT : undefined}
                >
                  Обновить с Jira
                </Button>
                <Button
                  icon={<ReloadOutlined />}
                  onClick={() => {
                    const keys = visibleJiraKeys();
                    if (!keys.length) {
                      notification.info({ title: 'На вкладке нет задач из Jira' });
                      return;
                    }
                    handleRefreshFromJira(keys);
                  }}
                  disabled={syncBlocked}
                  title={syncBlocked ? SYNC_BLOCKED_TEXT : 'Перечитать только задачи открытой вкладки'}
                >
                  Обновить только видимые
                </Button>
              </Space>
            )}
            <Button
              icon={<PlusOutlined />}
              type="primary"
              onClick={openCreate}
              disabled={refreshFromJiraMut.isPending}
              data-tour="backlog-manual-idea"
            >
              Идея вручную
            </Button>
          </Space>
        }
      />


      {budget.header}
      <BacklogManualModal
        open={manualOpen}
        item={editing}
        onClose={() => { setManualOpen(false); setEditing(null); }}
      />
      <BacklogLinkJiraModal
        open={linkOpen}
        item={linkTarget}
        onClose={() => { setLinkOpen(false); setLinkTarget(null); }}
      />
      {paramsTarget && <BacklogPlanningParamsModal
        item={paramsTarget}
        isProject={isProject(paramsTarget)}
        isStage={isStage(paramsTarget)}
        readOnly={projectReadOnly(paramsTarget)}
        onClose={() => setParamsTarget(null)}
      />}

      {showMinor && view !== 'archived' && (
        <MinorChangesCard teams={queryParams.teams} jiraBaseUrl={jiraBaseUrl} />
      )}

      <Tabs
        data-tour="backlog-tabs"
        activeKey={view}
        tabBarExtraContent={
          <Space size={8} wrap>
            {!!parentKeys.length && (
              <Button size="small" type="link" onClick={() => setOpen(parentKeys, !expandedKeys.length)}>
                {expandedKeys.length ? 'Свернуть все' : 'Развернуть все'}
              </Button>
            )}
          {view !== 'archived' ? (
            <Space size={8}>
              <Input className="backlog-search" size="small" allowClear placeholder="Ключ или название" style={{ width: 180 }}
                value={query} onChange={e => setQuery(e.target.value)} />
              {view === 'active' && stageTeam && (missing.length > 0 || missingOnly) && (
                <FilterTag checked={missingOnly} onChange={setMissingOnly}>Без этапов · {missing.length}</FilterTag>
              )}
              {(disputedCount > 0 || onlyDisputed) && (
                <FilterTag
                  checked={onlyDisputed}
                  onChange={setOnlyDisputed}
                  // Оранжевый — только значок: оранжевый текст плохо читается в светлой теме.
                  icon={<WarningOutlined aria-hidden style={onlyDisputed ? undefined : { color: 'var(--warn, #fa8c16)' }} />}
                >
                  Только спорные · {disputedCount}
                </FilterTag>
              )}
              {view === 'active' && (
                <FilterTag checked={onlyInPlan} onChange={setOnlyInPlan}>
                  В плане · {inPlanRows?.length ?? 0}
                </FilterTag>
              )}
              <FilterTag checked={showMinor} onChange={setShowMinor}>
                Минорные изменения
              </FilterTag>
            </Space>
          ) : null}
          </Space>
        }
        onChange={(k) => {
          const next = new URLSearchParams(searchParams);
          next.set('view', k);
          setSearchParams(next, { replace: true });
        }}
        items={[
          {
            key: 'quarterly',
            label: `Утверждённые (${quarterlyRows?.length ?? 0})`,
            children: quarterlyTable,
          },
          {
            key: 'active',
            label: `Бэклог (${activeRows?.length ?? 0})`,
            children: activeTable,
          },
          {
            key: 'archived',
            label: `Архив (${archivedRows?.length ?? 0})`,
            children: archivedTable,
          },
        ]}
      />
    </Space>
  );
}
