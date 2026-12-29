import { OrphanWarning } from '../components/ProjectStages';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import type { DragEndEvent } from '@dnd-kit/core';
import {
  Alert, App, Badge, Button, Card, Popconfirm, Select, Space, Switch, Tooltip, Typography,
} from 'antd';
import {
  BarChartOutlined, CheckCircleOutlined, CheckSquareTwoTone, ClockCircleOutlined,
  CodeOutlined, DeleteOutlined, DiffOutlined, FlagFilled, HistoryOutlined,
  PlusOutlined, RollbackOutlined, ShopOutlined, SwapOutlined, UserOutlined,
} from '@ant-design/icons';
import PageHeader from '../components/shared/PageHeader';
import planningHelp from '../../../docs/help/planning.md?raw';
import { useRegisterHelp } from '../contexts/HelpContext';
import PlanningCapacityPanel from '../components/planning/PlanningCapacityPanel';
import ScenarioCreateModal from '../components/planning/ScenarioCreateModal';
import ScenarioRulesEditor from '../components/planning/ScenarioRulesEditor';
import ExternalQaInput from '../components/planning/ExternalQaInput';
import ScenarioResourceSummary from '../components/planning/ScenarioResourceSummary';
import ApproveCelebration from '../components/planning/ApproveCelebration';
import ScenarioDeficitBadge from '../components/planning/ScenarioDeficitBadge';
import ScenarioDiffPanel from '../components/planning/ScenarioDiffPanel';
import ScenarioCompareDrawer from '../components/planning/ScenarioCompareDrawer';
import ScenarioRevisionHistoryDrawer from '../components/planning/ScenarioRevisionHistoryDrawer';
import InvolvementDefaultsDrawer from '../components/planning/InvolvementDefaultsDrawer';
import { useOpoCutoff } from '../hooks/useOpoCutoff';
import { useProjectStages } from '../hooks/useProjectStages';
import HoursBreakdownDrawer from '../components/hours/HoursBreakdownDrawer';
import EmployeeDrawer from '../components/capacity/EmployeeDrawer';
import { useScenarioContinuationInfo } from '../hooks/useScenarioContinuationInfo';
import {
  useScenarios,
  useScenario,
  useScenarioAllocations,
  usePatchAllocation,
  useDeleteScenario,
  useApproveScenario,
  useQuarterResults,
  useRevertScenario,
  useScenarioResource,
  useScenarioResourceSummary,
  useUpdateScenario,
  usePatchAllocationPerson,
  useSetAllocationSubgroup,
  useReorderAllocations,
  usePatchRowPriority,
} from '../hooks/usePlanning';
import NeighborsTakenBanner from '../components/planning/NeighborsTakenBanner';
import { TeamSelector } from '../components/planning/TeamSelector';
import { useGlobalTeamFilter } from '../hooks/useGlobalTeamFilter';
import { useAppearance, usePatchAppearance } from '../api/appearance';
import { DEFAULT_APPEARANCE } from '../contexts/appearanceDefaults';
import { useGlobalPeriod } from '../hooks/useGlobalPeriod';
import { usePersistedSearchParam } from '../hooks/usePersistedSearchParam';
import { defaultScenario, scenarioLabel, scenarioStorageKey } from '../utils/scenarioChoice';
import { useStickyViewportHeight } from '../hooks/useStickyViewportHeight';
import { useSkin } from '../contexts/ThemeContext';
import BacklogSections from '../components/planning/BacklogSections';
import { ScenarioResults } from '../components/planning/QuarterResultsLazy';
import CapacityDriftIndicator from '../components/planning/CapacityDriftIndicator';
import PultPlanningLayout from '../skins/pult/pages/PlanningLayout';
import { downloadScenarioXlsx } from '../api/exports';
import { trackAction } from '../lib/usage/track';
import { DARK_THEME, FONTS } from '../utils/constants';
import { useRoles } from '../hooks/useRoles';
import { useFinanceFields, useJiraBaseUrl, useQuarterResultsEnabled } from '../hooks/useSettings';
import type { FinanceFieldInfo } from '../api/uiConfig';
import { computeDeficitByRole, demandByAssigneeRole, reorderVisibleIds, scenarioRows, visibleAllocations } from '../utils/planning';
import { sectionId, SHARED, teamGroupFilter } from '../utils/projectGroups';
import { effectiveEstimate } from '../utils/allocationEstimates';
import { financeSortKey, ROLE_HEADS, sortColumns } from '../utils/allocationSort';
import { useScenarioSort } from '../hooks/useScenarioSort';
import { SortHead, SortNote } from '../components/planning/SortHead';
import { neighborsTakenRowIds } from '../utils/multiTeamProgress';
import type { PersonField } from '../api/planning';
import type { AllocationResponse, Role } from '../types/api';

const EMPTY_ROLES: Role[] = [];

const GRID = '24px 36px 60px minmax(220px, 1fr) 130px 130px 180px 260px 90px';
// Та же сетка + колонка «Группа» после разработчика — для команд с делением.
const GRID_WITH_SUBGROUP = '24px 36px 60px minmax(220px, 1fr) 130px 130px 140px 180px 260px 90px';
const GRID_GAP = 8;
// По колонке на каждое включённое финансовое поле проекта — после «Всего часов».
const FINANCE_COLUMN = ' 130px';
const NO_FINANCE: FinanceFieldInfo[] = [];
// Уже этой ширины список прокручивается вбок, а не сжимает «Идею» до нуля:
// колонки (у «Идеи» — её минимум) + зазоры + поля строки и полоса отметки слева.
const gridMinWidth = (tpl: string) => {
  const px = [...tpl.matchAll(/(\d+)px/g)].map((m) => Number(m[1]));
  return px.reduce((sum, w) => sum + w, 0) + (px.length - 1) * GRID_GAP + 32;
};


function rolesAffectedByAllocation(
  a: AllocationResponse,
  employees: { employee_id: string; role: string | null }[] | undefined,
): string[] {
  const eff = effectiveEstimate(a);
  const ea = eff.analyst;
  const ed = eff.dev;
  const eq = eff.qa;
  const eo = eff.opo;
  const r = a.opo_analyst_ratio ?? 0.5;
  const emp = employees?.find((e) => e.employee_id === a.assignee_employee_id);
  const role = emp?.role ?? a.assignee_role ?? null;
  const isAnalystSubstitute =
    role === 'RP' || role === 'project_manager' || role === 'consultant';
  const analystTarget = isAnalystSubstitute ? (role as string) : 'analyst';
  const out: string[] = [];
  if (ea + eo * r > 0) out.push(analystTarget);
  if (ed + eo * (1 - r) > 0) out.push('dev');
  if (eq > 0) out.push('qa');
  return out;
}

/**
 * Данные, состояние и обработчики «Сценариев» — общие для раскладки Aurora
 * и раскладок обложек. Раскладка только рисует.
 */
function usePlanningPage() {
  const { notification, modal } = App.useApp();
  const navigate = useNavigate();
  const [scenarioId, setScenarioId] = usePersistedSearchParam('scenario', scenarioStorageKey);
  const [createOpen, setCreateOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<'distribution' | 'rules'>('distribution');
  const [celebrate, setCelebrate] = useState(false);
  const [diffOpen, setDiffOpen] = useState(false);
  const [compareOpen, setCompareOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [involvementOpen, setInvolvementOpen] = useState(false);
  const [ungroupedDrawerId, setUngroupedDrawerId] = useState<string | null>(null);
  useRegisterHelp('Планирование сценариев', planningHelp);
  // Компактный режим — всегда включён; тумблер выпилен по запросу PM.
  const compact = true;

  const [flashingIds, setFlashingIds] = useState<Set<string>>(() => new Set());

  const flashRow = (allocId: string) => {
    setFlashingIds((prev) => {
      const next = new Set(prev);
      next.add(allocId);
      return next;
    });
    setTimeout(() => {
      setFlashingIds((prev) => {
        const next = new Set(prev);
        next.delete(allocId);
        return next;
      });
    }, 650);
  };

  const [pulsedRoles, setPulsedRoles] = useState<Set<string>>(() => new Set());

  const pulseRoles = (roles: string[]) => {
    if (roles.length === 0) return;
    setPulsedRoles((prev) => {
      const next = new Set(prev);
      roles.forEach((r) => next.add(r));
      return next;
    });
    setTimeout(() => {
      setPulsedRoles((prev) => {
        const next = new Set(prev);
        roles.forEach((r) => next.delete(r));
        return next;
      });
    }, 600);
  };

  const { data: roles = EMPTY_ROLES } = useRoles();
  const jiraSettings = useJiraBaseUrl();
  const jiraBaseUrl = jiraSettings.data?.base_url ?? '';
  const { queryParams, selectedSubgroups } = useGlobalTeamFilter();
  const { period } = useGlobalPeriod();
  const [breakdown, setBreakdown] = useState<{ open: boolean; issueId: string | null; issueKey: string }>({
    open: false, issueId: null, issueKey: '',
  });
  const [approval, setApproval] = useState<{ note: string; submit: (versions: Record<string, string | null>) => void } | null>(null);
  const { data: scenarios } = useScenarios(undefined, undefined, undefined, queryParams.teams);
  const { data: scenario } = useScenario(scenarioId);
  const { opoOffFor } = useOpoCutoff();
  const opoOff = opoOffFor(scenario?.year, scenario?.quarter);
  const { data: allocations, isLoading: allocLoading, isSaving: savingSelection } =
    useScenarioAllocations(scenarioId);
  const { data: continuation } = useScenarioContinuationInfo(scenarioId ?? undefined);

  // Берём только mutate: сам объект мутации пересоздаётся на каждый рендер и
  // ломал бы мемоизацию строк через колбэки ниже.
  const { mutate: patchAlloc } = usePatchAllocation(scenarioId);
  // Поднимать ли включённую задачу наверх — личная настройка пользователя.
  const appearance = useAppearance();
  // Галочка «поднимать наверх» меняет одну настройку поверх сохранённых на сервере.
  const updateAppearance = usePatchAppearance();
  const appearanceValue = appearance.data ?? DEFAULT_APPEARANCE;
  const liftIncluded = appearanceValue.scenario_lift_included;
  // Финансовые колонки: какие поля есть — решают настройки, показывать ли — сам пользователь.
  const financeFields = useFinanceFields().data ?? NO_FINANCE;
  const financeOn = appearanceValue.scenario_finance_columns;
  const financeColumns = financeOn ? financeFields : NO_FINANCE;
  const { mutate: patchPerson } = usePatchAllocationPerson();
  const updateScenario = useUpdateScenario();
  const deleteScenario = useDeleteScenario();
  const approve = useApproveScenario();
  const revert = useRevertScenario();

  // Запоминаем id, который сейчас удаляется, — иначе авто-выбор ниже успеет
  // снова взять его из стейл-кэша списка между `setScenarioId(null)` и
  // refetch'ем, и лечит 404 на useScenario/useScenarioAllocations.
  const deletingIdRef = useRef<string | null>(null);
  const rowRefs = useRef<Map<string, HTMLDivElement>>(new Map());

  // Явный выбор сохраняем и для бэклога. Иначе выбираем вариант текущего квартала.
  useEffect(() => {
    if (!scenarios) return;
    const available = scenarios.filter((s) => s.id !== deletingIdRef.current);
    if (scenarioId && available.some(s => s.id === scenarioId)) {
      localStorage.setItem(scenarioStorageKey, scenarioId);
      return;
    }
    const current = available.filter(s => s.year === period.year && s.quarter === 'Q' + period.quarter);
    const next = defaultScenario(current) ?? available[0];
    if (scenarioId || next) setScenarioId(next?.id ?? null);
  }, [scenarioId, scenarios, period.year, period.quarter]); // eslint-disable-line react-hooks/exhaustive-deps

  // Порядок строк — целиком с бэка (sort_order). Чек поднимает строку
  // наверх, снятие — оставляет на месте, drag&drop переписывает порядок.
  const orderedAllocations = useMemo(() => allocations ?? [], [allocations]);

  // Стабильные ссылки для мемоизированных строк: новый массив на каждый рендер
  // дёргал бы dnd-контекст и пересобирал выпадающий список в каждой строке.
  const reorderAllocs = useReorderAllocations();
  const quarterInt = useMemo(() => {
    if (!scenario?.quarter) return 0;
    const m = scenario.quarter.match(/Q(\d)/);
    return m ? Number(m[1]) : 0;
  }, [scenario]);

  // Ресурс команды — не зависит от конкретных включённых идей, грузится один раз.
  // Не дёргаем ручку пока у сценария не выбрана команда — иначе бэк вернёт 400.
  const { data: resourceBase } = useScenarioResource(
    scenarioId ?? undefined,
    !!scenario?.team,
  );

  const { data: resourceSummary } = useScenarioResourceSummary(
    scenarioId ?? '',
    !!scenario?.team,
  );

  // Запасной список исполнителя строки — состав команды сценария: если список
  // кандидатов из всех команд не загрузился, выбрать всё равно есть из кого.
  const teamAssigneeOptions = useMemo(
    () => (resourceBase?.employees ?? []).map((emp) => ({
      label: emp.display_name,
      value: emp.employee_id,
    })),
    [resourceBase?.employees],
  );

  const isDraft = scenario?.status === 'draft';
  // Показ результатов квартала выключен — не запрашиваем их и утверждаем без окна сдачи.
  const resultsOn = useQuarterResultsEnabled();
  const quarterResults = useQuarterResults(resultsOn ? scenarioId : null, scenario?.team, isDraft);
  const isApproved = scenario?.status === 'approved';

  const deficit = useMemo(() => {
    if (!resourceSummary || !allocations) return {};
    const demand = demandByAssigneeRole(allocations, resourceBase?.employees ?? [], resourceSummary.qa_counted !== false);
    return computeDeficitByRole(resourceSummary.available_for_backlog_by_role, demand);
  }, [resourceSummary, allocations, resourceBase]);

  const hasAnyDeficit = Object.keys(deficit).length > 0;

  const rowStateClass = (a: AllocationResponse): string => {
    const eff = effectiveEstimate(a);
    const total = eff.analyst + eff.dev + eff.qa + eff.opo;
    if (total <= 0) return 'row-state-no-estimates';
    if (a.included && hasAnyDeficit) return 'row-state-deficit';
    if (isApproved && a.included) return 'row-state-in-work';
    return '';
  };

  const scrollRowIntoView = (allocId: string) => {
    const el = rowRefs.current.get(allocId);
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const fullyVisible = rect.top >= 60 && rect.bottom <= window.innerHeight - 20;
    if (!fullyVisible) {
      el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  };

  const toggleAllocation = useCallback(
    (alloc: AllocationResponse, legacyStages = false) => {
      if (!scenarioId || !isDraft) return;
      flashRow(alloc.id);
      pulseRoles(rolesAffectedByAllocation(alloc, resourceBase?.employees));
      scrollRowIntoView(alloc.id);
      patchAlloc({
        scenarioId, allocId: alloc.id, legacyStages,
        data: { included: !alloc.included, lift: liftIncluded },
      });
    },
    [scenarioId, isDraft, resourceBase?.employees, patchAlloc, liftIncluded],
  );

  const registerRowRef = useCallback((id: string, el: HTMLDivElement | null) => {
    if (el) rowRefs.current.set(id, el);
    else rowRefs.current.delete(id);
  }, []);

  const handlePriorityChange = usePatchRowPriority(scenarioId);

  const handlePersonChange = useCallback(
    (alloc: AllocationResponse, field: PersonField, value: string | null) => {
      if (scenarioId) patchPerson({ scenarioId, alloc, field, value });
    },
    [patchPerson, scenarioId],
  );

  // === Группы внутри команды =============================================
  // Список групп приходит вместе со сводкой ресурса. Пусто — у команды нет
  // деления, и раздел выглядит ровно как до правки.
  const subgroups = useMemo(() => resourceSummary?.subgroups ?? [], [resourceSummary]);
  const groupFilter = useMemo(() => teamGroupFilter(selectedSubgroups, subgroups), [selectedSubgroups, subgroups]);
  const hasSubgroups = subgroups.length > 0;
  const ungrouped = resourceSummary?.ungrouped_employees ?? [];
  const subgroupOptions = useMemo(
    () => subgroups.map((g) => ({ label: g.name, value: g.id })),
    [subgroups],
  );

  const { byKey, data: stageIndex } = useProjectStages(scenario?.team);
  const missingStages = useMemo(() => new Set(stageIndex?.missing.map(row => row.key)), [stageIndex]);
  const sections = useMemo(() => {
    const section = (id: string | null, name: string, items: AllocationResponse[]) =>
      ({ id, name, items, rows: scenarioRows(items, byKey) });
    if (!hasSubgroups) {
      return [section(null, '', orderedAllocations)];
    }
    const byGroup = new Map<string, AllocationResponse[]>();
    // У старых утверждений этапы одного проекта могут быть у разных групп.
    for (const row of scenarioRows(orderedAllocations, byKey)) {
      const groups = new Set(row.items.map(sectionId));
      const key = groups.size > 1 ? SHARED : sectionId(row.items[0]);
      const bucket = byGroup.get(key);
      if (bucket) bucket.push(...row.items);
      else byGroup.set(key, [...row.items]);
    }
    const out = [...subgroups, { id: SHARED, name: 'Общие проекты' }]
      .map((g) => section(g.id, g.name, byGroup.get(g.id) ?? []))
      .filter((sec) => sec.items.length > 0);
    const orphans = [...byGroup].flatMap(([id, items]) =>
      id === SHARED || subgroups.some(g => g.id === id) ? [] : items);
    if (orphans.length) out.push(section('', 'Без группы', orphans));
    return out;
  }, [hasSubgroups, subgroups, orderedAllocations, byKey]);
  const rows = sections.flatMap(sec => sec.rows);
  const rowCount = rows.length;
  const includedCount = rows.filter(row => row.included).length;

  // Мультикомандные RFA: соседние команды уже взяли задачу, а здесь она не
  // включена. «Показать только их» оставляет в секциях только такие строки.
  // Только в черновике — в утверждённом отметки не поменять. Переключатель
  // помнит свой сценарий: другой сценарий открывается без фильтра.
  const neighborsTakenIds = useMemo(
    () => (isDraft ? neighborsTakenRowIds(visibleAllocations(orderedAllocations, groupFilter)) : new Set<string>()),
    [isDraft, orderedAllocations, groupFilter],
  );
  const [onlyNeighborsFor, setOnlyNeighborsFor] = useState<string | null>(null);
  const onlyNeighborsTaken = !!scenarioId && onlyNeighborsFor === scenarioId;
  const filteredSections = useMemo(() => {
    const neighborsOnly = onlyNeighborsTaken && neighborsTakenIds.size > 0;
    if (!neighborsOnly && !groupFilter) return sections;
    return sections
      .map((sec) => {
        const selected = visibleAllocations(sec.items, groupFilter);
        const items = neighborsOnly ? selected.filter(a => neighborsTakenIds.has(a.id)) : selected;
        return { ...sec, items, rows: scenarioRows(items, byKey) };
      })
      .filter((sec) => sec.items.length > 0);
  }, [sections, onlyNeighborsTaken, neighborsTakenIds, byKey, groupFilter]);
  // Сортировка по колонке — только вид на экране: порядок строк на сервере не меняется.
  const sortCtx = useMemo(() => ({ opoOff, groups: subgroupOptions }), [opoOff, subgroupOptions]);
  const sorting = useScenarioSort(
    filteredSections,
    useMemo(() => sortColumns(hasSubgroups, opoOff, financeColumns), [hasSubgroups, opoOff, financeColumns]),
    sortCtx,
    // Смена сценария, отбора или догрузка этапов и групп пересчитывает порядок; правка строки — нет.
    allocations ? [scenarioId, !!stageIndex, hasSubgroups, groupFilter?.ids, onlyNeighborsTaken].join('|') : null,
  );
  const { sort, sections: shownSections } = sorting;

  // FLIP-анимация перестановок: меряем top всех строк по data-alloc-id
  // ДО render'а (useLayoutEffect возвращает функцию, она НЕ для cleanup —
  // она вызывается перед следующим эффектом). Лучше: ref хранит prev positions,
  // обновляем после применения инверсии.
  // Правая колонка листается сама по себе — иначе её низ достижим только
  // после прокрутки всего бэклога. 72 = отступ sticky сверху + воздух снизу.

  const flipPrevTopsRef = useRef<Map<string, number>>(new Map());
  const flipManualRef = useRef('');
  const allocIdsKey = orderedAllocations.map((a) => a.id).join(',');
  const shownIdsKey = shownSections.flatMap((sec) => sec.items.map((a) => a.id)).join(',');

  // Шаг 1 (useLayoutEffect): СРАВНИВАЕМ текущий top с сохранённым prev,
  // если есть строка с большой delta — анимируем её FLIP-инверсией.
  // Шаг 2 (useEffect): после paint обновляем prev на текущие top'ы.
  // Этот двух-фазный паттерн нужен потому что useLayoutEffect срабатывает
  // ПОСЛЕ commit'а DOM с новым порядком — top уже новый, prev должен быть старым.
  useLayoutEffect(() => {
    const rows = document.querySelectorAll<HTMLElement>('[data-flip-wrapper]');
    const prev = flipPrevTopsRef.current;
    let maxDelta = 0;
    let mainId: string | null = null;
    const nextTops = new Map<string, number>();
    rows.forEach((el) => {
      const id = el.dataset.allocId!;
      const cur = el.getBoundingClientRect().top;
      nextTops.set(id, cur);
      const prevTop = prev.get(id);
      if (prevTop !== undefined) {
        const abs = Math.abs(prevTop - cur);
        if (abs > maxDelta) { maxDelta = abs; mainId = id; }
      }
    });
    // Сортировка и отбор переставляют много строк разом — их не анимируем, только запоминаем места.
    const manualMove = flipManualRef.current !== allocIdsKey;
    flipManualRef.current = allocIdsKey;
    if (manualMove && mainId && maxDelta > 5) {
      const el = document.querySelector<HTMLElement>(`[data-flip-wrapper][data-alloc-id="${mainId}"]`);
      if (el) {
        const prevTop = prev.get(mainId)!;
        const cur = nextTops.get(mainId)!;
        const delta = prevTop - cur;
        // Ставим инверсию без transition.
        el.style.transition = 'none';
        el.style.transform = `translate3d(0, ${delta}px, 0)`;
        // Ждём ДВА rAF (один для применения inversion, второй для гарантии браузерного paint).
        // void offsetHeight (force reflow) недостаточно — браузер всё равно
        // объединит установку инверсии и установку 0 в один paint, если они в одном тике.
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            el.style.transition = 'transform 1500ms cubic-bezier(0.22, 1, 0.36, 1)';
            el.style.transform = 'translate3d(0, 0, 0)';
            // transitionend bubbles up от child'ов (AntD checkbox/tag и т.д.)
            // — фильтруем по target и propertyName, иначе cleanup стрельнёт раньше.
            const cleanup = (ev: TransitionEvent) => {
              if (ev.target !== el || ev.propertyName !== 'transform') return;
              el.style.transition = '';
              el.style.transform = '';
              el.removeEventListener('transitionend', cleanup);
            };
            el.addEventListener('transitionend', cleanup);
          });
        });
      }
    }
    // Обновляем prev ТОЛЬКО ПОСЛЕ анимации (или сразу если ничего не анимировали),
    // чтобы следующий reorder сравнивался с актуальными «до» позициями.
    flipPrevTopsRef.current = nextTops;
  }, [allocIdsKey, shownIdsKey]);
  const handleDragEnd = ({ active, over }: DragEndEvent) => {
    if (!scenarioId || !isDraft || sort || !over || active.id === over.id) return;
    const section = shownSections.find(s => s.items.some(a => a.id === active.id));
    if (!section) return;
    const visible = section.rows.flatMap(row => row.project ? [] : row.items.map(a => a.id));
    const orderedIds = reorderVisibleIds(orderedAllocations.map(a => a.id), visible, String(active.id), String(over.id));
    if (orderedIds) reorderAllocs.mutate({ scenarioId, orderedIds });
  };
  const groupNotice = groupFilter && (
    <Alert type="info" showIcon style={{ marginBottom: 8 }}
      title={`Группы · ${groupFilter.label} · показано ${shownSections.reduce((n, s) => n + s.rows.length, 0)} из ${rowCount}`}
      description="В списке показана доля выбранных групп, если часы распределены. Сводка, ресурс, выгрузка и утверждение относятся ко всей команде." />
  );

  // Свёрнутые секции живут в браузере — у каждого планировщика свои.
  const [collapsedSections, setCollapsedSections] = useState<Set<string>>(() => {
    try {
      const raw = localStorage.getItem('planning.collapsedSubgroups');
      return new Set<string>(raw ? JSON.parse(raw) : []);
    } catch {
      return new Set<string>();
    }
  });
  const toggleSection = useCallback((id: string) => {
    setCollapsedSections((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      try {
        localStorage.setItem('planning.collapsedSubgroups', JSON.stringify([...next]));
      } catch {
        // приватный режим браузера — просто не запоминаем
      }
      return next;
    });
  }, []);

  const { mutate: setSubgroup } = useSetAllocationSubgroup();
  const handleSubgroupChange = useCallback(
    (issueId: string, subgroupId: string | null) => {
      if (!scenarioId) return;
      setSubgroup({ scenarioId, issueId, subgroupId });
    },
    [setSubgroup, scenarioId],
  );

  const handleOpenBreakdown = useCallback((issueId: string, issueKey: string) => {
    setBreakdown({ open: true, issueId, issueKey });
  }, []);

  const handleApprove = () => {
    if (!scenarioId) return;
    if (savingSelection) {
      notification.warning({ title: 'Дождитесь сохранения отметок перед утверждением' });
      return;
    }
    const rows = resultsOn ? quarterResults.data : {};
    if (!rows || quarterResults.isError || quarterResults.isFetching) {
      notification.warning({ title: quarterResults.error?.message ?? 'Дождитесь загрузки результатов квартала' });
      return;
    }
    const versions = Object.fromEntries(Object.entries(rows).map(([id, r]) => [id, r.version]));
    const submit = (versions: Record<string, string | null>) => approve.mutate({ id: scenarioId, versions }, {
      onSuccess: () => {
        trackAction('scenario_approved', scenarioId);
        setCelebrate(true);
        setTimeout(() => setCelebrate(false), 1700);
        notification.success({ title: 'Сценарий утверждён' });
      },
      onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }),
    });
    const hasResults = Object.keys(rows).length > 0;
    if (!hasResults && !groupFilter) return submit(versions);
    const note = groupFilter ? `Фильтр групп влияет только на список. В план войдут все отмеченные работы команды, включая скрытые. Всего включено ${includedCount} из ${rowCount}.` : '';
    // Результаты проверяют и правят в общем окне: оно само сохранит выбор и утвердит план.
    if (hasResults) return setApproval({ note, submit });
    modal.confirm({
      title: 'Утвердить план всей команды?',
      width: 580, okText: 'Утвердить всю команду', cancelText: 'Вернуться к плану',
      content: <p>{note}</p>,
      onOk: () => submit(versions),
    });
  };

  const handleRevert = () => {
    if (!scenarioId) return;
    revert.mutate(scenarioId, {
      onSuccess: () => notification.success({ title: 'Возвращено в черновик' }),
      onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }),
    });
  };

  const handleDelete = () => {
    if (!scenarioId) return;
    const id = scenarioId;
    deletingIdRef.current = id;
    setScenarioId(null);
    deleteScenario.mutate(id, {
      onSuccess: () => {
        notification.success({ title: 'Сценарий удалён' });
        deletingIdRef.current = null;
      },
      onError: (e) => {
        deletingIdRef.current = null;
        // Сценарий не удалён — остаёмся на нём (хук уже вернул его в список).
        setScenarioId(id);
        notification.error({ title: 'Не удалось удалить сценарий', description: (e as Error).message });
      },
    });
  };

  const handleTeamChange = (team: string | null) => {
    if (!scenarioId) return;
    updateScenario.mutate(
      { id: scenarioId, data: { team } },
      { onError: (e) => notification.error({ title: 'Ошибка', description: (e as Error).message }) },
    );
  };

  // Enter/потеря фокуса — сохранить; Esc AntD отменяет сам. Пустое и
  // неизменённое имя не отправляем. Разрешено и для утверждённого сценария.
  const handleRename = (next: string) => {
    const name = next.trim();
    if (!scenarioId || !name || name === scenario?.name) return;
    updateScenario.mutate(
      { id: scenarioId, data: { name } },
      { onError: (e) => notification.error({ title: 'Не удалось переименовать', description: (e as Error).message }) },
    );
  };

  const scenarioOptions = useMemo(
    () => (scenarios ?? []).map((s) => ({
      value: s.id,
      label: `${scenarioLabel(s, scenarios!)} · ${s.quarter ?? ''} ${s.year ?? ''}${s.status === 'approved' ? ' ✓' : ''}`,
    })),
    [scenarios],
  );
  const gridTemplate = (hasSubgroups ? GRID_WITH_SUBGROUP : GRID) + FINANCE_COLUMN.repeat(financeColumns.length);

  return {
    navigate,
    quarterResults,
    resultsOn,
    approval,
    setApproval,
    scenarioId,
    setScenarioId,
    createOpen,
    setCreateOpen,
    activeTab,
    setActiveTab,
    celebrate,
    diffOpen,
    setDiffOpen,
    compareOpen,
    setCompareOpen,
    historyOpen,
    setHistoryOpen,
    involvementOpen,
    setInvolvementOpen,
    ungroupedDrawerId,
    setUngroupedDrawerId,
    compact,
    flashingIds,
    pulsedRoles,
    roles,
    jiraBaseUrl,
    period,
    breakdown,
    setBreakdown,
    scenarios,
    scenario,
    opoOff,
    allocations,
    allocLoading,
    continuation,
    updateAppearance,
    liftIncluded,
    financeFields,
    financeOn,
    financeColumns,
    approve,
    revert,
    rowCount,
    includedCount,
    orderedAllocations,
    sort,
    sortLabel: sorting.sortLabel,
    sortStale: sorting.sortStale,
    toggleSort: sorting.toggleSort,
    resetSort: sorting.resetSort,
    resort: sorting.resort,
    handleDragEnd,
    quarterInt,
    resourceBase,
    resourceSummary,
    teamAssigneeOptions,
    isDraft,
    isApproved,
    deficit,
    hasAnyDeficit,
    rowStateClass,
    toggleAllocation,
    registerRowRef,
    handlePriorityChange,
    handlePersonChange,
    subgroups,
    hasSubgroups,
    ungrouped,
    subgroupOptions,
    missingStages,
    sections,
    neighborsTakenIds,
    onlyNeighborsTaken,
    setOnlyNeighborsFor,
    shownSections,
    groupNotice,
    collapsedSections,
    toggleSection,
    handleSubgroupChange,
    handleOpenBreakdown,
    handleApprove,
    handleRevert,
    handleDelete,
    handleTeamChange,
    handleRename,
    scenarioOptions,
    gridTemplate,
    gridMinWidth: gridMinWidth(gridTemplate),
    gridGap: GRID_GAP,
  };
}

export type PlanningPageState = ReturnType<typeof usePlanningPage>;

function AuroraPlanningLayout({ p }: { p: PlanningPageState }) {
  const {
    navigate,
    scenarioId,
    setScenarioId,
    createOpen,
    setCreateOpen,
    activeTab,
    setActiveTab,
    celebrate,
    diffOpen,
    setDiffOpen,
    compareOpen,
    setCompareOpen,
    historyOpen,
    setHistoryOpen,
    involvementOpen,
    setInvolvementOpen,
    ungroupedDrawerId,
    setUngroupedDrawerId,
    compact,
    pulsedRoles,
    period,
    breakdown,
    setBreakdown,
    scenario,
    opoOff,
    allocations,
    allocLoading,
    updateAppearance,
    liftIncluded,
    financeFields,
    financeOn,
    financeColumns,
    approve,
    revert,
    rowCount,
    includedCount,
    quarterInt,
    resourceBase,
    resourceSummary,
    isDraft,
    isApproved,
    deficit,
    hasSubgroups,
    ungrouped,
    neighborsTakenIds,
    onlyNeighborsTaken,
    setOnlyNeighborsFor,
    handleApprove,
    handleRevert,
    handleDelete,
    handleTeamChange,
    handleRename,
    scenarioOptions,
    gridTemplate,
    gridMinWidth,
  } = p;
  const [rightColumnEl, setRightColumnEl] = useState<HTMLDivElement | null>(null);
  const rightColumnHeight = useStickyViewportHeight(rightColumnEl, 72);

  return (
    <Space orientation="vertical" size={12} style={{ width: '100%' }}>
      <div>
      <PageHeader
        eyebrow="Планирование"
        title="Сценарии"
        subtitle="Отметьте галочками задачи из бэклога — сформируется план квартала"
        actions={
          <Space>
            <Select
              data-tour="planning-scenario-select"
              style={{ minWidth: 320 }}
              placeholder="Выберите сценарий"
              value={scenarioId ?? undefined}
              onChange={(v) => setScenarioId(v)}
              options={scenarioOptions}
              allowClear
              onClear={() => setScenarioId(null)}
            />
            <Tooltip title="Сравнить два сценария">
              <Button icon={<SwapOutlined />} onClick={() => setCompareOpen(true)}>
                Сравнить
              </Button>
            </Tooltip>
            <Tooltip title="Вовлечённость и нормированные работы">
              <Button onClick={() => setInvolvementOpen(true)} data-tour="planning-involvement">
                Вовлечённость
              </Button>
            </Tooltip>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)} data-tour="planning-new-scenario">
              Новый сценарий
            </Button>
          </Space>
        }
      />
      </div>

      <ScenarioCreateModal
        open={createOpen}
        onClose={(createdId) => {
          setCreateOpen(false);
          if (createdId) setScenarioId(createdId);
        }}
      />

      {!scenarioId && (
        <Card>
          <div style={{ textAlign: 'center', padding: 40, color: DARK_THEME.textMuted }}>
            Сценарии отсутствуют или не выбраны. Нажмите «Новый сценарий», чтобы
            начать планирование квартала.
          </div>
        </Card>
      )}

      {scenarioId && scenario && !scenario.team && (
        <Card>
          <Space orientation="vertical" size="large" style={{ width: '100%' }}>
            <Alert
              type="info"
              title="Для работы со сценарием выберите команду"
              description="Сценарий привязан к конкретной команде — именно по ней считается ресурс и загрузка."
              showIcon
            />
            <TeamSelector
              value={scenario.team || null}
              onChange={handleTeamChange}
            />
          </Space>
        </Card>
      )}

      {scenarioId && scenario && !!scenario.team && (
        // Намеренно plain `<div>`, не AntD `<Space>`: Space оборачивает каждого
        // ребёнка в `.ant-space-item`, который становится containing-block'ом
        // для `position: sticky` на ScenarioResourceSummary — и поскольку он
        // высотой ровно равен таблице, прилипать некуда. Тут все дочерние
        // элементы лежат прямо в flex-контейнере, и sticky упирается в его
        // полную высоту страницы.
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, width: '100%' }}>
          <Card
            styles={{ body: { padding: '14px 18px' } }}
            style={{ background: DARK_THEME.cardBg }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                <span data-tour="planning-scenario-name">
                <Typography.Text
                  editable={{
                    onChange: handleRename,
                    tooltip: 'Переименовать',
                    maxLength: 200,
                  }}
                  style={{ fontSize: 18, fontWeight: 600, color: DARK_THEME.textPrimary, margin: 0 }}
                >
                  {scenario.name}
                </Typography.Text>
                </span>
                <span style={{ color: DARK_THEME.textMuted, fontFamily: FONTS.mono, fontSize: 13 }}>
                  {scenario.quarter} {scenario.year}
                </span>
                <Badge
                  status={isApproved ? 'success' : 'processing'}
                  text={isApproved ? 'Утверждён' : 'Черновик'}
                />
                <ScenarioDeficitBadge deficit={deficit} />
                {allocations && (
                  <span style={{ color: DARK_THEME.textHint, fontSize: 12 }}>
                    включено {includedCount} из {rowCount}
                  </span>
                )}
              </div>
              <Space>
                {isDraft ? (
                  ungrouped.length > 0 ? (
                    <Tooltip title={`Сначала проставьте группы: ${ungrouped.map((u) => u.display_name).join(', ')}`}>
                      {/* Tooltip не показывается на disabled-кнопках без обёртки. */}
                      <span style={{ display: 'inline-block', cursor: 'not-allowed' }}>
                        <Button
                          type="primary"
                          icon={<CheckCircleOutlined />}
                          size="small"
                          disabled
                          data-tour="planning-approve"
                        >
                          Утвердить
                        </Button>
                      </span>
                    </Tooltip>
                  ) : (
                    <Button
                      type="primary"
                      icon={<CheckCircleOutlined />}
                      size="small"
                      onClick={handleApprove}
                      loading={approve.isPending}
                      data-tour="planning-approve"
                    >
                      Утвердить
                    </Button>
                  )
                ) : (
                  <Button
                    icon={<RollbackOutlined />}
                    size="small"
                    onClick={handleRevert}
                    loading={revert.isPending}
                    data-tour="planning-revert"
                  >
                    В черновик
                  </Button>
                )}
                {isApproved && scenario && (
                  <Button
                    size="small"
                    icon={<BarChartOutlined />}
                    onClick={() => navigate(`/resource-planning?scenario_id=${scenario.id}&quarter=${scenario.quarter}&year=${scenario.year}`)}
                    data-tour="planning-diagram"
                  >
                    Диаграмма
                  </Button>
                )}
                {isDraft && (
                  <Tooltip title="Сравнить с последним утверждённым">
                    <Button
                      icon={<DiffOutlined />}
                      size="small"
                      onClick={() => setDiffOpen(true)}
                    >
                      Diff
                    </Button>
                  </Tooltip>
                )}
                <Tooltip title="История ревизий и сравнение снапшотов">
                  <Button
                    icon={<HistoryOutlined />}
                    size="small"
                    onClick={() => setHistoryOpen(true)}
                  >
                    История
                  </Button>
                </Tooltip>
                <Tooltip title="При включении задача поднимается в начало списка">
                  <Space size={6} data-tour="planning-lift-toggle">
                    <Switch
                      size="small"
                      checked={liftIncluded}
                      onChange={(value) =>
                        updateAppearance.mutate({ scenario_lift_included: value })}
                    />
                    <span style={{ color: DARK_THEME.textHint, fontSize: 12 }}>
                      поднимать наверх
                    </span>
                  </Space>
                </Tooltip>
                {financeFields.length > 0 && (
                  <Tooltip title="Показать финансовые поля проекта из Jira колонками справа">
                    <Space size={6} data-tour="planning-finance-toggle">
                      <Switch
                        size="small"
                        checked={financeOn}
                        onChange={(value) =>
                          updateAppearance.mutate({ scenario_finance_columns: value })}
                      />
                      <span style={{ color: DARK_THEME.textHint, fontSize: 12 }}>
                        финансы
                      </span>
                    </Space>
                  </Tooltip>
                )}
                <Button
                  size="small"
                  onClick={() => {
                    downloadScenarioXlsx(scenarioId);
                    trackAction('scenario_xlsx_exported', scenarioId);
                  }}
                >
                  Экспорт
                </Button>
                {isDraft && (
                  <Popconfirm
                    title="Удалить сценарий?"
                    description="Вместе с раскладками. Отменить нельзя."
                    onConfirm={handleDelete}
                  >
                    <Button danger size="small" icon={<DeleteOutlined />} />
                  </Popconfirm>
                )}
              </Space>
            </div>
            {isApproved && scenarioId && (
              <CapacityDriftIndicator scenarioId={scenarioId} />
            )}
          </Card>

          <ScenarioResults p={p} />
          {isDraft && <OrphanWarning team={scenario.team} allocations={allocations ?? []} />}
          <ScenarioResourceSummary
            scenarioId={scenarioId}
            enabled={!!scenario.team}
            allocations={allocations ?? []}
            employees={resourceBase?.employees}
            pulsedRoles={pulsedRoles}
          />

          {/* Вкладки — на всю ширину над сеткой */}
          <div style={{
            display: 'flex',
            borderBottom: `1px solid ${DARK_THEME.border}`,
            marginBottom: 0,
          }}>
            {(['distribution', 'rules'] as const).map((key) => (
              <div
                key={key}
                data-tour={`planning-tab-${key}`}
                onClick={() => setActiveTab(key)}
                style={{
                  padding: '8px 16px',
                  cursor: 'pointer',
                  fontSize: 14,
                  borderBottom: activeTab === key ? `2px solid ${DARK_THEME.cyanPrimary}` : '2px solid transparent',
                  marginBottom: -1,
                  color: activeTab === key ? DARK_THEME.cyanPrimary : DARK_THEME.textMuted,
                  transition: 'color .15s',
                  userSelect: 'none' as const,
                }}
              >
                {key === 'distribution' ? 'Распределение' : 'Правила'}
              </div>
            ))}
          </div>

          {isDraft && ungrouped.length > 0 && (
            <Alert
              type="error"
              showIcon
              title={`Без группы: ${ungrouped.length} чел. — сценарий нельзя утвердить`}
              description={
                <>
                  {ungrouped.map((u, i) => (
                    <span key={u.employee_id}>
                      {i > 0 && ', '}
                      <a onClick={() => setUngroupedDrawerId(u.employee_id)}>{u.display_name}</a>
                    </span>
                  ))}
                  {' — '}
                  <a onClick={() => navigate('/capacity')}>Открыть «Ресурсы»</a>
                </>
              }
            />
          )}

          {p.groupNotice}
          {/* Двуколоночная сетка */}
          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 460px', gap: 16, alignItems: 'start' }}>
            {/* Левая колонка — контент активной вкладки */}
            {activeTab === 'distribution' ? (
              <Card
                title="Элементы бэклога"
                styles={{ body: { padding: 0, display: 'flex', flexDirection: 'column', flex: 1 } }}
                style={{ display: 'flex', flexDirection: 'column', flex: 1 }}
                loading={allocLoading}
                extra={
                  <Space size={16}>
                    <SortNote p={p} />
                    <span style={{ fontSize: 11, color: DARK_THEME.textMuted }}>
                      {isApproved
                        ? 'сценарий утверждён — отметки заблокированы'
                        : 'клик по строке переключает включение'}
                    </span>
                  </Space>
                }
              >
                {neighborsTakenIds.size > 0 && (
                  <NeighborsTakenBanner
                    count={neighborsTakenIds.size}
                    onlyThem={onlyNeighborsTaken}
                    onOnlyThemChange={(on) => setOnlyNeighborsFor(on ? scenarioId : null)}
                  />
                )}
                <div style={{ overflowX: 'auto' }}>
                <div style={{ minWidth: gridMinWidth }}>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: gridTemplate,
                    columnGap: GRID_GAP,
                    padding: compact ? '4px 14px' : '8px 14px',
                    borderBottom: `1px solid ${DARK_THEME.border}`,
                    background: DARK_THEME.darkAccent,
                    fontSize: 13,
                    fontWeight: 700,
                    color: DARK_THEME.textPrimary,
                    textTransform: 'uppercase',
                    letterSpacing: 0.6,
                  }}
                >
                  <span aria-hidden style={{ textAlign: 'center' }} />
                  <SortHead p={p} sortKey="included" title="Включено в сценарий" align="center">
                    <CheckSquareTwoTone
                      className="icon-tick"
                      twoToneColor={DARK_THEME.cyanPrimary}
                      style={{ fontSize: 16 }}
                    />
                  </SortHead>
                  <SortHead p={p} sortKey="priority" title="Приоритет" align="center">
                    <FlagFilled className="flag-wave" style={{ color: DARK_THEME.cyanPrimary, fontSize: 16 }} />
                  </SortHead>
                  <span style={{ display: 'flex', gap: 14 }}>
                    <SortHead p={p} sortKey="title">Идея</SortHead>
                    <SortHead p={p} sortKey="key">Ключ</SortHead>
                    <SortHead p={p} sortKey="status">Статус</SortHead>
                  </span>
                  <SortHead p={p} sortKey="analyst" style={{ gap: 6 }}>
                    <UserOutlined className="icon-bob" style={{ color: DARK_THEME.cyanPrimary, fontSize: 14 }} />
                    Аналитик
                  </SortHead>
                  <SortHead p={p} sortKey="developer" style={{ gap: 6 }}>
                    <CodeOutlined style={{ color: DARK_THEME.cyanPrimary, fontSize: 14 }} />
                    Разработчик
                  </SortHead>
                  {hasSubgroups && <SortHead p={p} sortKey="group">Группа</SortHead>}
                  <SortHead p={p} sortKey="customer" style={{ gap: 6 }}>
                    <ShopOutlined className="icon-wiggle" style={{ color: DARK_THEME.cyanPrimary, fontSize: 14 }} />
                    Заказчик
                  </SortHead>
                  <div style={{ display: 'flex', gap: 4 }}>
                    {(opoOff ? ROLE_HEADS.slice(0, 3) : ROLE_HEADS).map(([key, label]) => (
                      <SortHead key={key} p={p} sortKey={key} align="center" style={{ flex: 1, minWidth: 52 }}>{label}</SortHead>
                    ))}
                  </div>
                  <SortHead p={p} sortKey="total" align="right" style={{ gap: 6 }}>
                    <ClockCircleOutlined className="icon-spin-slow" style={{ color: DARK_THEME.cyanPrimary, fontSize: 14 }} />
                    Всего часов
                  </SortHead>
                  {financeColumns.map((f) => (
                    <SortHead key={f.key} p={p} sortKey={financeSortKey(f.key)} align="right"
                      style={{ textAlign: 'right', fontSize: 11, overflowWrap: 'anywhere' }}>{f.label}</SortHead>
                  ))}
                </div>
                <BacklogSections p={p} />
                </div>
                </div>
              </Card>
            ) : (
              <Card
                data-tour="planning-rules-card"
                title="Правила обязательных работ"
                styles={{ body: { padding: 14 } }}
                style={{ background: DARK_THEME.cardBg }}
              >
                <ScenarioRulesEditor scenarioId={scenarioId} />
              </Card>
            )}

            {/* Правая колонка — sticky сверху, со своей прокруткой: секции по
                группам сделали блок выше экрана, и без этого до его низа
                приходилось прокручивать весь бэклог. Высоту берём от реального
                контейнера прокрутки — в Aurora страница листается внутри
                собственного вьюпорта, и 100vh там обрезал нижнюю карточку. */}
            <div
              ref={setRightColumnEl}
              style={{
                position: 'sticky',
                top: 56,
                alignSelf: 'start',
                display: 'flex',
                flexDirection: 'column',
                gap: 12,
                maxHeight: rightColumnHeight,
                overflowY: 'auto',
                paddingRight: 4,
              }}
            >
              <PlanningCapacityPanel
                resourceBase={resourceBase}
                includedCount={includedCount}
                allocations={allocations ?? []}
                quarter={String(quarterInt)}
                scenarioId={scenarioId}
                summary={resourceSummary}
              />
              {resourceBase && resourceBase.qa_counted !== false && (
              <Card size="small" styles={{ body: { padding: 12 } }}>
                <ExternalQaInput
                  scenarioId={scenarioId}
                  value={scenario.external_qa_hours}
                  disabled={!isDraft}
                />
              </Card>
              )}
            </div>
          </div>
        </div>
      )}
      {scenario && allocations && isDraft && (
        <ScenarioDiffPanel
          open={diffOpen}
          onClose={() => setDiffOpen(false)}
          draftScenario={scenario}
          draftAllocations={allocations}
        />
      )}
      <ScenarioCompareDrawer
        open={compareOpen}
        onClose={() => setCompareOpen(false)}
        initialScenarioId={scenarioId ?? undefined}
      />
      <ScenarioRevisionHistoryDrawer
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        scenarioId={scenarioId}
      />
      <InvolvementDefaultsDrawer
        open={involvementOpen}
        onClose={() => setInvolvementOpen(false)}
        team={scenario?.team ?? null}
        scenarioId={scenarioId}
      />
      <ApproveCelebration visible={celebrate} />
      <EmployeeDrawer
        employeeId={ungroupedDrawerId}
        onClose={() => setUngroupedDrawerId(null)}
      />
      <HoursBreakdownDrawer
        open={breakdown.open}
        onClose={() => setBreakdown((b) => ({ ...b, open: false }))}
        issueId={breakdown.issueId}
        issueKey={breakdown.issueKey}
        year={period.year}
        quarter={period.quarter}
      />
    </Space>
  );
}

export default function PlanningPage() {
  const p = usePlanningPage();
  const skin = useSkin();
  if (skin === 'pult') return <PultPlanningLayout p={p} />;
  return <AuroraPlanningLayout p={p} />;
}
