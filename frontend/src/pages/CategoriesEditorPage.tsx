import { ProjectOffers, ContextProject } from '../components/ProjectOffers';
import { CategoryPicker } from '../components/CategoryPicker';
import { rememberChoice } from '../utils/categoryHistory';
import { useAuth } from '../hooks/useAuth';
import { useState, useMemo, useEffect, useCallback, useRef, memo, type HTMLAttributes, type Key, type SyntheticEvent } from 'react';
import { useTeamRegistry } from '../hooks/useTeamRegistry';
import { useSetIssueSubgroup } from '../hooks/useIssueTree';
import {
  Button, Space, Table, Tag, App,
  Select, Typography, Modal, Checkbox,
  Empty, Input, Popover, Tooltip, Switch, Popconfirm, Pagination,
  type TableProps,
} from 'antd';
import type { TableRef } from 'antd/es/table';
import { CheckOutlined, CloseOutlined } from '@ant-design/icons';
import categoriesHelp from '../../../docs/help/categories.md?raw';
import { useRegisterHelp } from '../contexts/HelpContext';
import { useQueryClient } from '@tanstack/react-query';
import { Resizable } from 'react-resizable';
import 'react-resizable/css/styles.css';
import { useJiraBaseUrl } from '../hooks/useSettings';
import { useGlobalTeamFilter } from '../hooks/useGlobalTeamFilter';
import { useScopeProjects } from '../hooks/useScope';
import { formatDateOnly, daysSince } from '../utils/format';
import { statusTagColor } from '../utils/status';
import { DARK_THEME } from '../utils/constants';
import { useCategories } from '../hooks/useCategories';
import { useSetIssueInclude, useBatchSetCategory, useVerifyIssue } from '../hooks/useIssueTree';
import {
  issueRootsKey,
  useIssueRoots,
  useIssueTreeCounts,
  useLoadChildrenMutation,
} from '../hooks/useIssueLazyTree';
import { getIssueChildrenByTab, getTreeRoots, locateIssue } from '../api/issues';
import StageTypeCell from '../components/StageTypeCell';
import type { IssueTreeRootNode, IssueTreeRootsPage } from '../types/api';
import {
  buildRootsQuery,
  clampPage,
  pageOfOffset,
  sortRows,
  ROOTS_DEFAULT_PAGE_SIZE,
  ROOTS_PAGE_SIZES,
  type RootSort,
  type TriageTab,
} from '../utils/categoryTriage';
import { plural } from '../utils/plural';

const { Text } = Typography;

// ─── Category config tab (tree) ─────────────────────────────────

type ResizableTitleProps = HTMLAttributes<HTMLTableCellElement> & {
  width?: number;
  onResize?: (e: SyntheticEvent, data: { size: { width: number; height: number } }) => void;
};

function ResizableTitle({ onResize, width, ...rest }: ResizableTitleProps) {
  if (!width) return <th {...rest} />;
  return (
    <Resizable
      width={width}
      height={0}
      handle={
        <span
          className="react-resizable-handle"
          onClick={(e) => e.stopPropagation()}
        />
      }
      onResize={onResize}
      draggableOpts={{ enableUserSelectHack: false }}
    >
      <th {...rest} />
    </Resizable>
  );
}

type TreeNodeWithChildren = IssueTreeRootNode & {
  children?: TreeNodeWithChildren[];
  __depth?: number;
};

type InnerTab = TriageTab;
type SearchMode = 'filter' | 'jump';
const SEARCH_MODE: SearchMode = import.meta.env.VITE_CATEGORIES_SEARCH_MODE === 'filter' ? 'filter' : 'jump';
const QUEUE_ORDER: InnerTab[] = ['stack', 'active', 'initiatives', 'archive_target', 'archive'];
const QUEUE_META: Record<InnerTab, { title: string; hint: string; tone: string }> = {
  stack: { title: 'К разбору', hint: 'без решения', tone: 'attention' },
  active: { title: 'Активные', hint: 'попадают в анализ', tone: 'success' },
  initiatives: { title: 'Проекты', hint: 'проекты, этапы и самостоятельные задачи', tone: 'warning' },
  archive_target: { title: 'Архив проектов и этапов', hint: 'квартальные цели старых периодов', tone: 'archive' },
  archive: { title: 'Архив неактуальных задач', hint: 'старые и не актуальные задачи', tone: 'muted' },
};

function countUnverifiedBelow(node: TreeNodeWithChildren): number {
  let count = 0;
  for (const child of node.children ?? []) {
    if (!child.category_verified) count++;
    count += countUnverifiedBelow(child);
  }
  return count;
}

// ─── Memoised table cells ────────────────────────────────────────
// Cell rerenders are driven by primitive per-row props, not the whole
// record — so selecting a checkbox (which only flips rowSelection)
// never re-enters these components.

type CategoryCellProps = {
  projectTeam?: string;
  projectRole?: 'project' | 'stage';
  quick: boolean;
  historyKey: string;
  parentKey: string | null;
  recommendation?: string;
  issueId: string;
  isGroup: boolean;
  isContext: boolean;
  hasChildren: boolean;
  hasPending: boolean;
  pendingValue: string | undefined;
  assignedValue: string | undefined;
  derivedCategory: string | null;
  categoryOptions: { value: string; label: string }[];
  categoryLabels: Record<string, string>;
  saving: boolean;
  onChange: (issueId: string, code: string | null) => void;
  onSave: (issueId: string, cascade: boolean) => void;
};

const CategoryCell = memo(function CategoryCell({
  projectTeam, projectRole, issueId, isGroup, isContext, hasChildren, quick, historyKey, parentKey, recommendation,
  hasPending, pendingValue, assignedValue,
  derivedCategory,
  categoryOptions, categoryLabels, saving, onChange, onSave,
}: CategoryCellProps) {
  const [popOpen, setPopOpen] = useState(false);
  if (isGroup) return null;
  if (isContext) return projectTeam && projectRole === 'project'
    ? <ContextProject team={projectTeam} id={issueId} /> : <Text type="secondary" style={{ fontSize: 11 }}>контекст</Text>;
  const value = hasPending ? pendingValue : assignedValue;
  const projectHint = !hasPending && !parentKey && projectRole === 'project' && recommendation;
  const placeholderCode = !value && !projectHint ? derivedCategory : null;
  const placeholderLabel = placeholderCode
    ? (categoryLabels[placeholderCode] || placeholderCode)
    : 'Не назначена';
  // Кнопка сохранения только когда выбранная категория отличается от сохранённой.
  const hasChange = hasPending && (pendingValue ?? null) !== (assignedValue ?? null);
  return (
    <div onClick={(e) => e.stopPropagation()} style={{ display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center' }}>
      {quick ? (
        <CategoryPicker small storageKey={historyKey} parentKey={parentKey} recommendation={recommendation}
          options={categoryOptions} placeholder={placeholderLabel} value={value}
          onChange={val => onChange(issueId, val || null)}
          style={{
            opacity: !value && placeholderCode ? 'var(--dim-opacity, 0.6)' : 1,
            boxShadow: hasPending ? `0 0 4px ${DARK_THEME.cyanPrimary}` : undefined,
          }}
        />
      ) : (
        <Select
          placeholder={placeholderLabel}
          value={value}
          onChange={(val) => onChange(issueId, val || null)}
          allowClear
          size="small"
          style={{
            flex: 1,
            minWidth: 0,
            opacity: !value && placeholderCode ? 'var(--dim-opacity, 0.6)' : 1,
            boxShadow: hasPending ? `0 0 4px ${DARK_THEME.cyanPrimary}` : undefined,
          }}
          options={categoryOptions}
        />
      )}
      {hasChange && (
        hasChildren ? (
          <Popover
            open={popOpen}
            onOpenChange={setPopOpen}
            trigger="click"
            title="Сохранить категорию"
            content={
              <Space orientation="vertical" size={4}>
                <Button size="small" block onClick={() => { setPopOpen(false); onSave(issueId, false); }}>
                  Только эту задачу
                </Button>
                <Button size="small" block onClick={() => { setPopOpen(false); onSave(issueId, true); }}>
                  И всё поддерево
                </Button>
              </Space>
            }
          >
            <Button size="small" type="primary" icon={<CheckOutlined />} loading={saving} title="Сохранить категорию" />
          </Popover>
        ) : (
          <Button
            size="small"
            type="primary"
            icon={<CheckOutlined />}
            loading={saving}
            title="Сохранить категорию"
            onClick={() => onSave(issueId, false)}
          />
        )
      )}
      {projectHint && (
        <Button type="link" size="small" style={{ width: '100%', justifyContent: 'start', padding: 0 }}
          onClick={() => onChange(issueId, projectHint)}>
          Рекомендуется · {categoryLabels[projectHint]}
        </Button>
      )}
    </div>
  );
});

type IncludeCellProps = {
  issueId: string;
  isGroup: boolean;
  isContext: boolean;
  checked: boolean;
  onToggle: (issueId: string, checked: boolean) => void;
};

const IncludeCell = memo(function IncludeCell({
  issueId, isGroup, isContext, checked, onToggle,
}: IncludeCellProps) {
  if (isGroup) return null;
  return (
    <span onClick={(e) => e.stopPropagation()}>
      <Checkbox
        checked={checked}
        disabled={isContext}
        onChange={(e) => onToggle(issueId, e.target.checked)}
      />
    </span>
  );
});

// Constant Table props — lifted out of render so every click doesn't
// hand AntD a fresh object reference.
const tableComponents = { header: { cell: ResizableTitle } };
const tableScroll = { x: 1540, y: 'calc(100vh - 420px)' };

export default function CategoriesEditorPage() {
  const { notification, message } = App.useApp();
  const qc = useQueryClient();
  const { user } = useAuth();
  const historyKey = 'category-choice:' + user?.id;
  const [quick, setQuick] = useState(() => localStorage.getItem(historyKey + ':quick') !== 'off');
  const { queryParams: globalQueryParams } = useGlobalTeamFilter();
  const selectedTeams = useMemo(
    () => (globalQueryParams.teams ? globalQueryParams.teams.split(',').filter(Boolean) : []),
    [globalQueryParams.teams],
  );
  const [hiddenStatuses, setHiddenStatuses] = useState<string[]>([]);
  const [searchQuery, setSearchQuery] = useState('');
  const normalizedSearch = searchQuery.trim().toLowerCase();
  const [jumpedKey, setJumpedKey] = useState<string | null>(null);

  // Группы выбранных команд. Колонка появляется, только если у команды
  // включён признак деления — у остальных стопка как раньше.
  const { data: teamRegistry = [] } = useTeamRegistry();
  const setIssueSubgroupMut = useSetIssueSubgroup();
  const subgroupOptions = useMemo(
    () =>
      teamRegistry
        .filter((t) => t.has_subgroups)
        .filter((t) => selectedTeams.length === 0 || selectedTeams.includes(t.name))
        .flatMap((t) =>
          t.subgroups.map((g) => ({ value: g.id, label: g.name, team: t.name })),
        ),
    [teamRegistry, selectedTeams],
  );
  const anyTeamSplit = subgroupOptions.length > 0;

  const [widths, setWidths] = useState<Record<string, number>>({
    key: 130, summary: 380, status: 140, statusChanged: 150, goals: 110,
    stage_type: 180, category: 260, subgroup: 170, include: 80,
    verify: 160,
  });
  const [innerTab, setInnerTab] = useState<InnerTab>('stack');
  const [onlyMoved, setOnlyMoved] = useState(false);
  // «Только переехавшие» есть только в «К разбору».
  const onlyMovedActive = onlyMoved && innerTab === 'stack';
  // Порядок верхних строк по колонке — считает сервер по всей очереди.
  const [sort, setSort] = useState<RootSort>(null);
  const [pageSize, setPageSize] = useState(ROOTS_DEFAULT_PAGE_SIZE);
  const tableRef = useRef<TableRef>(null);
  const [pendingCats, setPendingCats] = useState<Map<string, string | null>>(new Map());
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  // Отмеченные контекстные строки с любых страниц — категорию они не получают.
  const [selectedContextIds, setSelectedContextIds] = useState<Set<string>>(new Set());
  const [bulkModalOpen, setBulkModalOpen] = useState(false);
  const [bulkCategory, setBulkCategory] = useState<string | undefined>();
  // Какая из двух кнопок диалога нажата — нужно только для спиннера на ней.
  const [bulkMode, setBulkMode] = useState<'all' | 'empty' | 'reset' | null>(null);
  const [savingRowId, setSavingRowId] = useState<string | null>(null);
  const verifyMut = useVerifyIssue();
  useRegisterHelp('Категоризация задач', categoriesHelp);

  const scopeProjects = useScopeProjects();
  const scopeKeys = (scopeProjects.data ?? []).map(p => p.jira_project_key).join(',');

  // Очередь приходит страницами верхних строк. Смена очереди, отбора или
  // порядка начинает с первой страницы — без лишнего запроса старой.
  const rootsInput = useMemo(() => ({
    projectKeys: scopeKeys || undefined,
    teams: selectedTeams.length > 0 ? selectedTeams.join(',') : undefined,
    tab: innerTab,
    search: SEARCH_MODE === 'filter' ? (normalizedSearch || undefined) : undefined,
    pageSize,
    sort,
    hiddenStatuses,
    onlyMoved,
  }), [scopeKeys, selectedTeams, innerTab, normalizedSearch, pageSize, sort, hiddenStatuses, onlyMoved]);
  const listSignature = JSON.stringify(buildRootsQuery({ ...rootsInput, page: 1 }));
  const [pageState, setPageState] = useState({ signature: listSignature, page: 1 });
  const page = pageState.signature === listSignature ? pageState.page : 1;
  const setPage = useCallback((next: number) => {
    setPageState({ signature: listSignature, page: next });
    tableRef.current?.scrollTo({ top: 0 });
  }, [listSignature]);
  const rootsParams = useMemo(() => buildRootsQuery({ ...rootsInput, page }), [rootsInput, page]);
  const rootsQuery = useIssueRoots(rootsParams);
  const rootItems = rootsQuery.data?.items;
  const rootsTotal = rootsQuery.data?.total ?? 0;

  // Разобрали хвост очереди — остаёмся на последней непустой странице.
  useEffect(() => {
    if (!rootsQuery.data || rootsQuery.isPlaceholderData) return;
    const clamped = clampPage(page, pageSize, rootsQuery.data.total);
    if (clamped !== page) setPage(clamped);
  }, [rootsQuery.data, rootsQuery.isPlaceholderData, page, pageSize, setPage]);
  const countsQuery = useIssueTreeCounts({
    project_keys: scopeKeys || undefined,
    teams: selectedTeams.length > 0 ? selectedTeams.join(',') : undefined,
  });

  const jiraSettings = useJiraBaseUrl();
  const jiraBaseUrl = jiraSettings.data?.base_url ?? '';
  const setIncludeMut = useSetIssueInclude();
  const batchCategoryMut = useBatchSetCategory();
  const { options: categoryOptions, labels: categoryLabels } = useCategories();

  // ─── Lazy expand state ────────────────────────────────────────

  const [loadedChildren, setLoadedChildren] = useState<Map<string, IssueTreeRootNode[]>>(new Map());
  const loadChildrenMut = useLoadChildrenMutation();

  const jumpRequest = useRef(0);
  const preparedTab = useRef<InnerTab | null>(null);
  useEffect(() => {
    jumpRequest.current++;
  }, [listSignature]);

  // Reset loaded children and expanded keys on tab/scope/team change.
  // В режиме 'filter' сброс также при изменении поиска (т.к. дерево
  // перефильтровывается на сервере). В 'jump' дерево не зависит от
  // поиска — не сбрасываем, чтобы раскрытый путь не схлопывался.
  // «Только переехавшие» тоже отбирает подзадачи на сервере — сброс.
  useEffect(() => {
    if (preparedTab.current === innerTab) {
      preparedTab.current = null;
      return; // Страница и раскрытый путь уже подготовлены поиском.
    }
    setLoadedChildren(new Map());
    setExpandedRowKeys([]);
    setJumpedKey(null);
    if (innerTab !== 'stack') setOnlyMoved(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [innerTab, selectedTeams.join(','), scopeKeys, onlyMovedActive, ...(SEARCH_MODE === 'filter' ? [normalizedSearch] : [])]);

  const onExpand = useCallback(async (expanded: boolean, record: TreeNodeWithChildren) => {
    if (!expanded) return;
    if (loadedChildren.has(record.id)) return;
    if (!record.has_children) return;
    const children = await loadChildrenMut.mutateAsync({
      parentId: record.id,
      tab: innerTab,
      teams: selectedTeams.length > 0 ? selectedTeams.join(',') : undefined,
      project_keys: scopeKeys || undefined,
      search: SEARCH_MODE === 'filter' ? (normalizedSearch || undefined) : undefined,
      only_moved: onlyMovedActive,
    });
    setLoadedChildren(prev => {
      const next = new Map(prev);
      next.set(record.id, children);
      return next;
    });
  }, [loadedChildren, loadChildrenMut, innerTab, selectedTeams, scopeKeys, normalizedSearch, onlyMovedActive]);

  // ─── Группа: правка строки без перезагрузки дерева ───────────

  const [savingSubgroupId, setSavingSubgroupId] = useState<string | null>(null);

  const patchSubgroupRow = useCallback((
    issueId: string,
    assigned: string | null,
    resolved: string | null,
    source: string | null,
  ) => {
    const patch = (n: IssueTreeRootNode): IssueTreeRootNode =>
      n.id === issueId
        ? { ...n, assigned_subgroup_id: assigned, subgroup_id: resolved, subgroup_source: source }
        : n;
    qc.setQueriesData<IssueTreeRootsPage>(
      { queryKey: ['issues', 'tree', 'roots'] },
      (old) => (old ? { ...old, items: old.items.map(patch) } : old),
    );
    setLoadedChildren(prev => {
      const next = new Map(prev);
      prev.forEach((kids, parentId) => {
        if (kids.some(k => k.id === issueId)) next.set(parentId, kids.map(patch));
      });
      return next;
    });
  }, [qc]);

  /** Перечитывает только уже раскрытые уровни под строкой — наследуемая группа детей. */
  const reloadLoadedSubtree = useCallback(async (rootId: string) => {
    const ids: string[] = [];
    const walk = (id: string) => {
      const kids = loadedChildren.get(id);
      if (!kids) return;
      ids.push(id);
      kids.forEach(k => walk(k.id));
    };
    walk(rootId);
    if (ids.length === 0) return;
    const fetched = await Promise.all(ids.map(id => loadChildrenMut.mutateAsync({
      parentId: id,
      tab: innerTab,
      teams: selectedTeams.length > 0 ? selectedTeams.join(',') : undefined,
      project_keys: scopeKeys || undefined,
      search: SEARCH_MODE === 'filter' ? (normalizedSearch || undefined) : undefined,
      only_moved: onlyMovedActive,
    })));
    setLoadedChildren(prev => {
      const next = new Map(prev);
      ids.forEach((id, i) => next.set(id, fetched[i]));
      return next;
    });
  }, [loadedChildren, loadChildrenMut, innerTab, selectedTeams, scopeKeys, normalizedSearch, onlyMovedActive]);

  // ─── displayData from roots + loadedChildren ─────────────────

  const passesHiddenStatuses = useCallback((n: IssueTreeRootNode): boolean =>
    !hiddenStatuses.includes(n.status) || n.is_context,
  [hiddenStatuses]);

  const displayData = useMemo<TreeNodeWithChildren[]>(() => {
    const makeStub = (parent: IssueTreeRootNode, depth: number): TreeNodeWithChildren => ({
      ...parent,
      id: `__loading__${parent.id}`,
      key: '',
      summary: 'Загрузка…',
      issue_type: 'group',
      is_context: false,
      is_container: false,
      has_children: false,
      descendant_count: 0,
      descendant_match_count: 0,
      __depth: depth,
    } as TreeNodeWithChildren);
    const attachChildren = (node: IssueTreeRootNode, depth: number): TreeNodeWithChildren => {
      const row: TreeNodeWithChildren = { ...node, __depth: depth };
      const kids = loadedChildren.get(node.id);
      if (kids) {
        // Верхние строки отбирает и сортирует сервер, раскрытые подзадачи — здесь.
        const real = sortRows(kids.filter(passesHiddenStatuses), sort);
        if (real.length) row.children = real.map(k => attachChildren(k, depth + 1));
      } else if (node.has_children) {
        // Пока потомки не загружены, оставляем стрелку раскрытия.
        row.children = [makeStub(node, depth + 1)];
      }
      return row;
    };
    return (rootItems ?? []).filter(passesHiddenStatuses).map(r => attachChildren(r, 0));
  }, [rootItems, loadedChildren, passesHiddenStatuses, sort]);

  // «Только переехавшие» отбирает сервер: ветки, где сама задача или любая
  // ниже сменила родителя, и внутри них — только путь к таким задачам.

  // ─── Статусы для «Скрытых статусов»: вся очередь + раскрытые строки ──

  const queueStatuses = rootsQuery.data?.statuses;
  const parentCategories = useMemo(() => {
    const categories = new Map<string, string | null>();
    const add = (node: IssueTreeRootNode) => {
      categories.set(node.key, pendingCats.has(node.id) ? pendingCats.get(node.id) ?? null : node.assigned_category ?? node.category);
    };
    rootItems?.forEach(add);
    loadedChildren.forEach(nodes => nodes.forEach(add));
    return categories;
  }, [rootItems, loadedChildren, pendingCats]);

  const uniqueStatuses = useMemo(() => {
    const s = new Set<string>(queueStatuses ?? []);
    Array.from(loadedChildren.values()).flat().forEach(n => { if (n.status) s.add(n.status); });
    return Array.from(s).sort();
  }, [queueStatuses, loadedChildren]);

  // ─── Tab counters from server ─────────────────────────────────

  const counts = useMemo(
    () => countsQuery.data ?? { stack: 0, active: 0, initiatives: 0, archive_target: 0, archive: 0 },
    [countsQuery.data],
  );

  const queueItems = useMemo(() => QUEUE_ORDER.map(key => ({
    key,
    count: counts[key],
    ...QUEUE_META[key],
  })), [counts]);

  // ─── setPendingCategory: только этой строки ──────────────────
  // Каскад на потомков делает бэкенд при verify cascade=true:
  // /issues/{id}/verify с category_code применяет код к корню + всем
  // невериф потомкам (уже верифицированные не трогаются). PM выбирает
  // код в Select родителя → жмёт «Подтвердить +N» в той же строке.

  const setPendingCategory = useCallback((issueId: string, code: string | null) => {
    setPendingCats(prev => {
      const next = new Map(prev);
      next.set(issueId, code);
      return next;
    });
  }, []);

  // ─── Context rows set ─────────────────────────────────────────

  const contextIdSet = useMemo(() => {
    const out = new Set<string>(selectedContextIds);
    (rootItems ?? []).forEach(n => { if (n.is_context) out.add(n.id); });
    Array.from(loadedChildren.values()).flat().forEach(n => { if (n.is_context) out.add(n.id); });
    return out;
  }, [rootItems, loadedChildren, selectedContextIds]);

  const applicableSelectedIds = useMemo(
    () => selectedIds.filter(id => !contextIdSet.has(id)),
    [selectedIds, contextIdSet],
  );

  const applyBulkCategory = async (overwrite: boolean) => {
    if (!bulkCategory || applicableSelectedIds.length === 0) return;
    setBulkMode(overwrite ? 'all' : 'empty');
    try {
      const res = await batchCategoryMut.mutateAsync({
        issueIds: applicableSelectedIds,
        categoryCode: bulkCategory,
        verify: true,
        overwrite,
      });
      rememberChoice(historyKey, bulkCategory);
      // Дерево уже помечено устаревшим в самой мутации — повторный вызов
      // отменял бы начатую перезагрузку и запускал её заново.
      void refreshLoadedChildren();
      setPendingCats(prev => {
        if (prev.size === 0) return prev;
        const next = new Map(prev);
        applicableSelectedIds.forEach(id => next.delete(id));
        return next;
      });
      setBulkModalOpen(false);
      setBulkCategory(undefined);
      setSelectedIds([]);
      const archived = res.archived_ids.length;
      const cascaded = res.cascaded_ids?.length ?? 0;
      const totalApplied = applicableSelectedIds.length + cascaded;
      const parts: string[] = [];
      if (cascaded > 0) parts.push(`включая потомков без своей категории: ${cascaded}`);
      if (archived > 0) parts.push(`в архив: ${archived}`);
      if (parts.length > 0) {
        notification.success({
          title: `Применено категорий: ${totalApplied}`,
          description: parts.join(' · '),
        });
      } else {
        message.success(`Применено категорий: ${totalApplied}`);
      }
    } catch (e) {
      notification.error({ title: 'Ошибка применения категории', description: (e as Error).message });
    }
  };

  const applyBulkReset = async () => {
    if (applicableSelectedIds.length === 0) return;
    setBulkMode('reset');
    try {
      const res = await batchCategoryMut.mutateAsync({
        issueIds: applicableSelectedIds,
        categoryCode: null,
        verify: false,
        overwrite: true,
      });
      void refreshLoadedChildren();
      setPendingCats(prev => {
        if (prev.size === 0) return prev;
        const next = new Map(prev);
        applicableSelectedIds.forEach(id => next.delete(id));
        return next;
      });
      setBulkModalOpen(false);
      setBulkCategory(undefined);
      setSelectedIds([]);
      const total = res.updated + (res.cascaded_ids?.length ?? 0);
      message.success(`Сброшено категорий: ${total} — задачи вернулись в «К разбору»`);
    } catch (e) {
      notification.error({ title: 'Ошибка сброса категории', description: (e as Error).message });
    }
  };

  // ─── Refresh loaded children after mutations ────────────────
  // Server-side invalidation рефетчит только корни (useIssueRoots), а
  // дети в loadedChildren остаются устаревшими — строки не уходят с
  // вкладки «К разбору» пока пользователь не свернёт/раскроет родителя.
  const refreshLoadedChildren = useCallback(async () => {
    const parentIds = Array.from(loadedChildren.keys());
    if (parentIds.length === 0) return;
    const next = new Map<string, IssueTreeRootNode[]>();
    await Promise.all(parentIds.map(async (pid) => {
      try {
        const kids = await getIssueChildrenByTab(pid, innerTab, {
          teams: selectedTeams.length > 0 ? selectedTeams.join(',') : undefined,
          project_keys: scopeKeys || undefined,
          search: SEARCH_MODE === 'filter' ? (normalizedSearch || undefined) : undefined,
          only_moved: onlyMovedActive,
        });
        next.set(pid, kids);
      } catch {
        const stale = loadedChildren.get(pid);
        if (stale) next.set(pid, stale);
      }
    }));
    setLoadedChildren(next);
  }, [loadedChildren, innerTab, selectedTeams, scopeKeys, normalizedSearch, onlyMovedActive]);

  // ─── Mutations → invalidate tree ─────────────────────────────

  const toggleInclude = useCallback((issueId: string, hasChildren: boolean, checked: boolean) => {
    setIncludeMut.mutate(
      { issueId, include: checked, recursive: hasChildren },
      {
        onError: (err) => notification.error({ title: 'Ошибка', description: err.message }),
      },
    );
  }, [setIncludeMut, notification]);

  const handleVerify = useCallback((
    issueId: string,
    cascade: boolean,
  ) => {
    const hasCategoryCode = pendingCats.has(issueId);
    const categoryCode = hasCategoryCode ? (pendingCats.get(issueId) ?? null) : null;
    verifyMut.mutate(
      { issueId, cascade, categoryCode, hasCategoryCode },
      {
        onSuccess: () => {
          rememberChoice(historyKey, categoryCode);
          void refreshLoadedChildren();
          if (hasCategoryCode) {
            setPendingCats(prev => {
              if (!prev.has(issueId)) return prev;
              const next = new Map(prev);
              next.delete(issueId);
              return next;
            });
          }
        },
        onError: (err) => notification.error({ title: 'Ошибка верификации', description: (err as Error).message }),
      },
    );
  }, [historyKey, pendingCats, verifyMut, notification, refreshLoadedChildren]);

  // ─── Точечное сохранение категории одной строки ───────────────
  // cascade=false → только эта задача; cascade=true → и всё поддерево.
  // Опирается на тот же verify-эндпоинт, что и «Подтвердить», но
  // доступно на всех вкладках и показывается только при изменении.
  const handleSaveRow = useCallback((issueId: string, cascade: boolean) => {
    setSavingRowId(issueId);
    const hasCategoryCode = pendingCats.has(issueId);
    const categoryCode = hasCategoryCode ? (pendingCats.get(issueId) ?? null) : null;
    verifyMut.mutate(
      { issueId, cascade, categoryCode, hasCategoryCode },
      {
        onSuccess: () => {
          rememberChoice(historyKey, categoryCode);
          void refreshLoadedChildren();
          setPendingCats(prev => {
            if (!prev.has(issueId)) return prev;
            const next = new Map(prev);
            next.delete(issueId);
            return next;
          });
        },
        onError: (err) => notification.error({ title: 'Ошибка сохранения', description: (err as Error).message }),
        onSettled: () => setSavingRowId(null),
      },
    );
  }, [historyKey, pendingCats, verifyMut, refreshLoadedChildren, notification]);

  const handleResize = useCallback((colKey: string) =>
    (_: SyntheticEvent, { size }: { size: { width: number; height: number } }) => {
      setWidths(w => ({ ...w, [colKey]: size.width }));
    },
  []);

  // ─── Expand/collapse ─────────────────────────────────────────

  const [expandedRowKeys, setExpandedRowKeys] = useState<readonly Key[]>([]);

  const tableExpandable = useMemo(
    () => ({
      expandedRowKeys,
      onExpandedRowsChange: setExpandedRowKeys,
      onExpand,
      expandRowByClick: true,
    }),
    [expandedRowKeys, onExpand],
  );

  const expandAll = useCallback(async () => {
    const SAFETY_LIMIT = 500;
    const newLoaded = new Map(loadedChildren);
    const expandIds = new Set<string>(expandedRowKeys.map(String));
    const visited = new Set<string>();
    const queue: IssueTreeRootNode[] = [...(rootItems ?? [])];
    let safety = 0;
    while (queue.length > 0 && safety < SAFETY_LIMIT) {
      safety++;
      const node = queue.shift()!;
      if (visited.has(node.id)) continue;
      visited.add(node.id);
      if (!node.has_children) continue;
      expandIds.add(node.id);
      let kids = newLoaded.get(node.id);
      if (!kids) {
        kids = await loadChildrenMut.mutateAsync({
          parentId: node.id,
          tab: innerTab,
          teams: selectedTeams.length > 0 ? selectedTeams.join(',') : undefined,
          project_keys: scopeKeys || undefined,
          search: SEARCH_MODE === 'filter' ? (normalizedSearch || undefined) : undefined,
          only_moved: onlyMovedActive,
        });
        newLoaded.set(node.id, kids);
      }
      queue.push(...kids);
    }
    if (safety >= SAFETY_LIMIT) {
      message.warning(`Дерево слишком большое — раскрытие остановлено на ${SAFETY_LIMIT} узлах.`);
    }
    setLoadedChildren(newLoaded);
    setExpandedRowKeys(Array.from(expandIds));
  }, [rootItems, loadedChildren, expandedRowKeys, loadChildrenMut, innerTab, message, selectedTeams, scopeKeys, normalizedSearch, onlyMovedActive]);

  const collapseAll = useCallback(() => {
    setExpandedRowKeys([]);
    setLoadedChildren(new Map());
  }, []);

  // ─── Jump-to flow ────────────────────────────────────────────
  const jumpToSearch = useCallback(async (raw: string) => {
    const request = ++jumpRequest.current;
    const key = raw.trim().toUpperCase();
    if (!key) { setJumpedKey(null); return; }
    try {
      const located = await locateIssue(key);
      if (request !== jumpRequest.current) return;
      if (!located.found || !located.id || !located.tab) {
        message.warning(`Задача ${key} не найдена`);
        return;
      }

      // Вкладку контекстного родителя определяют задачи команды под ним.
      // Если он уже в дереве, остаёмся здесь, даже когда его категория другая.
      const path = [...located.ancestor_ids, located.id];
      const firstTab = contextIdSet.has(located.id) ? innerTab : located.tab;
      const tabs = new Set([firstTab, located.tab, innerTab, ...QUEUE_ORDER]);
      for (const tab of tabs) {
        const target = { ...rootsInput, tab, onlyMoved: onlyMovedActive && tab === 'stack' };
        const first = buildRootsQuery({ ...target, page: 1 });
        const focus = await getTreeRoots({ ...first, focus_id: located.id });
        if (request !== jumpRequest.current) return;
        if (!focus.focus_found) continue;
        let row = focus.items.find(item => item.id === path[0]);
        if (!row || !passesHiddenStatuses(row)) continue;

        const switching = tab !== innerTab;
        const children = new Map(switching ? [] : loadedChildren);
        for (const [index, parentId] of located.ancestor_ids.entries()) {
          const opts = {
            teams: first.teams, project_keys: first.project_keys, search: first.search,
            only_moved: target.onlyMoved,
          };
          let kids = children.get(parentId) ?? await getIssueChildrenByTab(parentId, tab, opts);
          if (request !== jumpRequest.current) return;
          const nextId = path[index + 1];
          // В длинной ветке искомая строка может быть за пределами первых 200.
          if (kids.length >= 200 && !kids.some(item => item.id === nextId)) {
            const exact = await getIssueChildrenByTab(parentId, tab, { ...opts, search: key });
            if (request !== jumpRequest.current) return;
            kids = [...kids, ...exact.filter(item => item.id === nextId)];
          }
          row = kids.find(item => item.id === nextId && passesHiddenStatuses(item));
          if (!row) break;
          children.set(parentId, kids);
        }
        // На другой вкладке разрешён только контекст. Скрытые строки не открываем.
        if (!row || (tab !== located.tab && !row.is_context)) continue;

        const targetPage = pageOfOffset(focus.offset, pageSize);
        qc.setQueryData(issueRootsKey(buildRootsQuery({ ...target, page: targetPage })), focus);
        if (switching) {
          preparedTab.current = tab;
          setOnlyMoved(false);
          setInnerTab(tab);
        }
        setPageState({ signature: JSON.stringify(first), page: targetPage });
        setLoadedChildren(children);
        setExpandedRowKeys([...new Set([...(switching ? [] : expandedRowKeys), ...located.ancestor_ids])]);
        setJumpedKey(key);
        requestAnimationFrame(() => {
          document.querySelector<HTMLElement>(`tr[data-row-key="${located.id}"]`)
            ?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
        return;
      }
      message.warning(`Задача ${key} недоступна при текущих фильтрах`);
    } catch (e) {
      if (request === jumpRequest.current) {
        notification.error({ title: 'Не удалось найти задачу', description: (e as Error).message });
      }
    }
  }, [innerTab, rootsInput, onlyMovedActive, contextIdSet, loadedChildren, expandedRowKeys, passesHiddenStatuses, pageSize, qc, message, notification]);

  // Переход по ссылке «…?q=КЛЮЧ» (значок в строке сценария): тот же поиск, что по Enter.
  // Ждём проекты и первую страницу очереди: смена отбора отменяет начатый поиск.
  const linkedKey = useRef(new URLSearchParams(window.location.search).get('q')?.trim() || null);
  useEffect(() => {
    const key = linkedKey.current;
    if (!key || scopeProjects.isLoading || rootsQuery.isLoading || rootsQuery.isPlaceholderData) return;
    // Отложенный старт: повторный проход эффектов (StrictMode) иначе отменил бы поиск.
    const timer = setTimeout(() => {
      linkedKey.current = null;
      setSearchQuery(key);
      void jumpToSearch(key);
    });
    return () => clearTimeout(timer);
  }, [scopeProjects.isLoading, rootsQuery.isLoading, rootsQuery.isPlaceholderData, jumpToSearch]);

  // ─── Columns ──────────────────────────────────────────────────

  const baseColumns = useMemo(() => {
    const base = [
      {
        title: 'Ключ',
        dataIndex: 'key',
        key: 'key',
        width: widths.key,
        render: (key: string, record: IssueTreeRootNode) => {
          if (record.issue_type === 'group' || !key) return null;
          if (!jiraBaseUrl) return <Text strong style={{ whiteSpace: 'nowrap' }}>{key}</Text>;
          return (
            <Typography.Link href={`${jiraBaseUrl}/browse/${key}`} target="_blank" rel="noreferrer" style={{ whiteSpace: 'nowrap' }}>
              {key}
            </Typography.Link>
          );
        },
      },
      {
        title: 'Название',
        dataIndex: 'summary',
        key: 'summary',
        width: widths.summary,
        render: (s: string, record: TreeNodeWithChildren) => {
          const count = record.descendant_match_count ?? 0;
          return (
            <span>
              <Text>{s}</Text>
              {record.stage_info && record.category === 'initiatives_rfa' &&
                <Tag style={{ marginLeft: 6 }}>Этап проекта</Tag>}
              {count > 0 && (
                <Tag
                  color="default"
                  style={{ marginLeft: 6, fontSize: 11 }}
                  title="Подчинённых задач на этой вкладке"
                >
                  {count}
                </Tag>
              )}
              {record.parent_changed && (
                <Tooltip
                  title={`Задача переехала из ${record.category_context_key ?? '—'} (была ${categoryLabels[record.category_context ?? ''] ?? 'нет категории'}). Проверьте категорию.`}
                >
                  <Tag color="orange" style={{ marginLeft: 6, fontSize: 11 }}>
                    сменился родитель
                  </Tag>
                </Tooltip>
              )}
            </span>
          );
        },
      },
      {
        title: 'Тип этапа', key: 'stage_type', width: widths.stage_type,
        render: (_: unknown, record: TreeNodeWithChildren) => <StageTypeCell row={record} refresh={refreshLoadedChildren} />,
      },
      {
        title: 'Категория',
        key: 'category',
        width: widths.category,
        className: 'category-column',
        render: (_: unknown, record: TreeNodeWithChildren) => (
          <CategoryCell
            projectRole={record.stage_info ? 'stage' : /^(инициатива|initiative)/i.test(record.issue_type) ? 'project' : undefined}
            projectTeam={selectedTeams.length === 1 ? selectedTeams[0] : undefined}
            quick={quick}
            historyKey={historyKey}
            parentKey={record.parent_key}
            recommendation={record.recommended_category ?? (record.stage_info?.kind ? 'initiatives_rfa'
              : (record.parent_key && parentCategories.get(record.parent_key)) || undefined)}
            issueId={record.id}
            isGroup={record.issue_type === 'group'}
            isContext={!!record.is_context}
            hasChildren={!!record.has_children || (record.children?.length ?? 0) > 0}
            hasPending={pendingCats.has(record.id)}
            pendingValue={pendingCats.get(record.id) ?? undefined}
            assignedValue={record.assigned_category || undefined}
            derivedCategory={record.category}
            categoryOptions={categoryOptions}
            categoryLabels={categoryLabels}
            saving={savingRowId === record.id}
            onChange={setPendingCategory}
            onSave={handleSaveRow}
          />
        ),
      },
      ...(anyTeamSplit ? [{
        title: 'Группа',
        key: 'subgroup',
        width: widths.subgroup,
        render: (_: unknown, record: TreeNodeWithChildren) => {
          if (record.issue_type === 'group' || record.is_context) return null;
          const assigned = record.assigned_subgroup_id ?? null;
          const resolved = record.subgroup_id ?? null;
          const options = subgroupOptions.filter(option => option.team === record.team);
          if (!options.length) return null;
          const source = record.subgroup_source;
          const hint =
            source === 'inherited'
              ? 'Унаследовано от родителя'
              : source === 'guess'
                ? 'Предположение по исполнителю'
                : undefined;
          return (
            <Tooltip title={hint}>
              {/* обёртка гасит клик — иначе строка сворачивается/разворачивается */}
              <div onClick={(e) => e.stopPropagation()}>
              <Select
                allowClear
                size="small"
                style={{ width: '100%', opacity: assigned ? 1 : 'var(--dim-opacity, 0.65)' }}
                // Унаследованная или предположенная группа бледнее явной; в светлых
                // темах прозрачности нет — приглушает цвет текста.
                styles={assigned ? undefined : { content: { color: 'var(--dim-text, inherit)' } }}
                placeholder="Группа"
                value={resolved ?? undefined}
                options={options}
                loading={savingSubgroupId === record.id}
                onChange={(next: string | null) => {
                  const value = next ?? null;
                  setSavingSubgroupId(record.id);
                  setIssueSubgroupMut.mutate(
                    { issueId: record.id, subgroupId: value },
                    {
                      onSuccess: (res) => {
                        patchSubgroupRow(record.id, value, res.subgroup_id, res.source ?? null);
                        void reloadLoadedSubtree(record.id);
                      },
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
        title: 'Статус',
        dataIndex: 'status',
        key: 'status',
        width: widths.status,
        render: (v: string, record: IssueTreeRootNode) =>
          v ? <Tag color={statusTagColor(v, record.status_category)}>{v}</Tag> : null,
      },
      {
        title: 'Статус изменён',
        dataIndex: 'status_changed_at',
        key: 'statusChanged',
        width: widths.statusChanged,
        // Сортирует сервер по всей очереди (страницы идут подряд).
        sorter: true,
        sortOrder: sort?.field === 'status_changed_at' ? sort.order : null,
        render: (iso: string | null, record: IssueTreeRootNode) => {
          if (record.issue_type === 'group') return null;
          if (!iso) return <Text type="secondary">—</Text>;
          const days = daysSince(iso);
          let ageColor: string = DARK_THEME.textMuted;
          if (days !== null) {
            if (days >= 365) ageColor = '#ff7875';
            else if (days >= 180) ageColor = DARK_THEME.yellow;
          }
          return (
            <Space orientation="vertical" size={0} style={{ lineHeight: 1.1 }}>
              <Text style={{ fontSize: 12 }}>{formatDateOnly(iso)}</Text>
              {days !== null && (
                <Text style={{ fontSize: 11, color: ageColor }}>{days} д назад</Text>
              )}
            </Space>
          );
        },
      },
      {
        title: 'Цели',
        dataIndex: 'goals',
        key: 'goals',
        width: widths.goals,
        sorter: true,
        sortOrder: sort?.field === 'goals' ? sort.order : null,
        render: (v: string | null, record: IssueTreeRootNode) => {
          if (record.issue_type === 'group') return null;
          if (!v) return <Text type="secondary">—</Text>;
          return (
            <Space size={4} wrap>
              {v.split(',').map(s => s.trim()).filter(Boolean).map(tag => (
                <Tag key={tag} color="purple">{tag}</Tag>
              ))}
            </Space>
          );
        },
      },
      {
        title: 'В анализ',
        key: 'include',
        width: widths.include,
        render: (_: unknown, record: TreeNodeWithChildren) => (
          <IncludeCell
            issueId={record.id}
            isGroup={record.issue_type === 'group'}
            isContext={!!record.is_context}
            checked={record.include_in_analysis}
            onToggle={(id, checked) =>
              toggleInclude(id, (record.children?.length ?? 0) > 0, checked)
            }
          />
        ),
      },
    ];
    return base.map(col => ({
      ...col,
      onHeaderCell: () => ({
        width: col.width,
        onResize: handleResize(col.key),
        ...(col.key === 'category' ? { 'data-tour': 'categories-col-category' } : {}),
      }),
    }));
  }, [
    widths, jiraBaseUrl, refreshLoadedChildren,
    selectedTeams, quick, historyKey, parentCategories, pendingCats, categoryOptions, categoryLabels, savingRowId,
    setPendingCategory, toggleInclude, handleResize, handleSaveRow,
    anyTeamSplit, subgroupOptions, setIssueSubgroupMut, savingSubgroupId, patchSubgroupRow, reloadLoadedSubtree,
    sort,
  ]);

  const handleTableChange = useCallback<NonNullable<TableProps<TreeNodeWithChildren>['onChange']>>(
    (_pagination, _filters, sorter) => {
      const s = Array.isArray(sorter) ? sorter[0] : sorter;
      const field = s?.columnKey === 'statusChanged' ? 'status_changed_at'
        : s?.columnKey === 'goals' ? 'goals' : null;
      setSort(field && s.order ? { field, order: s.order } : null);
    },
    [],
  );

  const stackExtraColumns = useMemo(() => [
    {
      title: 'Действие',
      key: 'verify',
      width: widths.verify,
      onHeaderCell: () => ({ width: widths.verify, onResize: handleResize('verify') }),
      render: (_: unknown, record: TreeNodeWithChildren) => {
        if (record.issue_type === 'group' || record.is_context) return null;
        const hasChildren = (record.children?.length ?? 0) > 0;
        const unverifiedBelow = hasChildren ? countUnverifiedBelow(record) : 0;
        if (hasChildren) {
          return (
            <Button
              type="primary"
              size="small"
              loading={verifyMut.isPending}
              onClick={(e) => { e.stopPropagation(); handleVerify(record.id, true); }}
            >
              Подтвердить{unverifiedBelow > 0 ? ` +${unverifiedBelow}` : ''}
            </Button>
          );
        }
        return (
          <Button
            size="small"
            loading={verifyMut.isPending}
            onClick={(e) => { e.stopPropagation(); handleVerify(record.id, false); }}
          >
            Подтвердить
          </Button>
        );
      },
    },
  ], [widths.verify, verifyMut.isPending, handleVerify, handleResize]);

  const columns = innerTab === 'stack'
    ? [...baseColumns, ...stackExtraColumns]
    : baseColumns;

  // rowSelection is stable across everything but selectedIds changes, so
  // AntD updates only the checkbox column internally.
  // Context rows are selectable (as a cascade handle for their subtree),
  // but the apply step filters them out so they don't pick up a category.
  // Отметки на других страницах сохраняются — массовое действие видит все.
  const rowSelection = useMemo(() => ({
    selectedRowKeys: selectedIds,
    preserveSelectedRowKeys: true,
    onChange: (keys: React.Key[], rows: (TreeNodeWithChildren | undefined)[]) => {
      setSelectedIds(keys.map(String));
      setSelectedContextIds(new Set(rows.filter(r => r?.is_context).map(r => r!.id)));
    },
    checkStrictly: false,
    getCheckboxProps: (record: TreeNodeWithChildren) => ({
      disabled: record.issue_type === 'group',
    }),
  }), [selectedIds]);

  const rowClassName = useCallback((record: TreeNodeWithChildren) => {
    const depth = Math.min(record.__depth ?? 0, 5);
    const hasKids = (record.children?.length ?? 0) > 0;
    const ctx = record.is_context ? ' tree-row-context' : '';
    const hitKey = SEARCH_MODE === 'jump' ? jumpedKey : (normalizedSearch || null);
    const hit = hitKey && (record.key || '').toLowerCase() === hitKey.toLowerCase()
      ? ' tree-row-search-hit'
      : '';
    return `tree-row-depth-${depth}${hasKids ? ' tree-row-has-children' : ''}${ctx}${hit}`;
  }, [normalizedSearch, jumpedKey]);

  const emptyText = (
    <Empty
      image={Empty.PRESENTED_IMAGE_SIMPLE}
      description={
        <Space orientation="vertical" size={4}>
          <Text strong>{innerTab === 'stack' ? 'Все задачи разобраны' : `В очереди «${QUEUE_META[innerTab].title}» пока пусто`}</Text>
          <Text type="secondary">
            {innerTab === 'stack'
              ? 'В этой очереди нет задач без решения. Проверьте активные задачи или обновите данные.'
              : 'Смените очередь или фильтр, чтобы продолжить разбор.'}
          </Text>
        </Space>
      }
    >
      {innerTab === 'stack' ? (
        <Button type="primary" onClick={() => setInnerTab('active')}>
          Перейти к активным
        </Button>
      ) : (
        <Button onClick={() => setInnerTab('stack')}>
          Перейти к разбору
        </Button>
      )}
    </Empty>
  );

  return (
    <Space orientation="vertical" className="category-triage-shell">
      <section className="category-triage-header">
        <Space orientation="vertical" size={4}>
          <Typography.Title level={2} style={{ margin: 0 }}>
            Разбор задач
          </Typography.Title>
          <Text type="secondary">
            Выберите задачи, назначьте категорию и сохраните черновик.
          </Text>
        </Space>
        <Space wrap size="middle">
          <Space>
            {selectedTeams.length === 1 && <ProjectOffers key={selectedTeams[0]} team={selectedTeams[0]} />}
            <Switch size="small" checked={quick} aria-label="Быстрый выбор" onChange={checked => {
              setQuick(checked);
              localStorage.setItem(historyKey + ':quick', checked ? 'on' : 'off');
            }} />
            <Text>Быстрый выбор</Text>
          </Space>
          <Tag color={counts.stack > 0 ? 'gold' : 'cyan'} className="category-triage-attention" data-tour="categories-waiting">
            {counts.stack} {plural(counts.stack, 'ждёт', 'ждут', 'ждут')} разбора
          </Tag>
        </Space>
      </section>

      <div className="category-queue-summary" aria-label="Очереди разбора задач" data-tour="categories-queues">
        {queueItems.map(item => (
          <button
            key={item.key}
            type="button"
            className={`category-queue-card category-queue-${item.tone}${innerTab === item.key ? ' is-active' : ''}`}
            onClick={() => setInnerTab(item.key)}
          >
            <span className="category-queue-count">{item.count}</span>
            <span className="category-queue-title">{item.title}</span>
            <span className="category-queue-hint">{item.hint}</span>
          </button>
        ))}
      </div>

      <div className="category-toolbar">
        <Space wrap>
          <Select
            mode="multiple"
            placeholder="Скрытые статусы"
            value={hiddenStatuses}
            onChange={setHiddenStatuses}
            allowClear
            style={{ minWidth: 280 }}
            options={uniqueStatuses.map(s => ({ value: s, label: s }))}
            maxTagCount="responsive"
          />
          <Button size="small" onClick={expandAll}>Развернуть всё</Button>
          <Button size="small" onClick={collapseAll}>Свернуть всё</Button>
          <Input.Search
            placeholder={SEARCH_MODE === 'jump'
              ? 'Ключ во всех вкладках · Enter'
              : 'Поиск по ключу или названию'}
            value={searchQuery}
            onChange={(e) => {
              jumpRequest.current++;
              setSearchQuery(e.target.value);
              if (SEARCH_MODE === 'jump' && !e.target.value.trim()) setJumpedKey(null);
            }}
            onSearch={(v) => {
              if (SEARCH_MODE === 'jump' || /^[a-z][a-z0-9_]*-\d+$/i.test(v.trim())) void jumpToSearch(v);
              else setSearchQuery(v);
            }}
            allowClear
            size="small"
            style={{ width: 280 }}
          />
          {innerTab === 'stack' && (
            <Space size={6}>
              <Switch size="small" checked={onlyMoved} onChange={setOnlyMoved} />
              <Text style={{ whiteSpace: 'nowrap' }}>Только переехавшие</Text>
            </Space>
          )}
        </Space>
        <Space wrap>
          {rootsQuery.isFetching && (
            <Button
              danger
              icon={<CloseOutlined />}
              onClick={() => qc.cancelQueries({ queryKey: ['issues', 'tree', 'roots'] })}
            >
              Отменить загрузку
            </Button>
          )}
          <Button
            icon={<CheckOutlined />}
            disabled={applicableSelectedIds.length === 0}
            onClick={() => setBulkModalOpen(true)}
            data-tour="categories-bulk"
          >
            Категория для отмеченных ({applicableSelectedIds.length})
          </Button>
        </Space>
      </div>
      <div className="category-table-wrap" data-tour="categories-table">
        <Table<TreeNodeWithChildren>
          ref={tableRef}
          className="category-issue-table"
          dataSource={displayData}
          columns={columns as never}
          components={tableComponents}
          rowKey="id"
          rowSelection={rowSelection}
          rowClassName={rowClassName}
          loading={rootsQuery.isFetching || loadChildrenMut.isPending}
          pagination={false}
          onChange={handleTableChange}
          size="small"
          expandable={tableExpandable}
          scroll={tableScroll}
          locale={{ emptyText }}
        />
      </div>
      <Pagination
        size="small"
        align="end"
        current={page}
        pageSize={pageSize}
        total={rootsTotal}
        pageSizeOptions={ROOTS_PAGE_SIZES}
        showSizeChanger
        hideOnSinglePage
        showTotal={(total, [from, to]) =>
          `Строки ${from}–${to} из ${total.toLocaleString('ru-RU')}`}
        onChange={(next, size) => {
          if (size !== pageSize) setPageSize(size);
          else setPage(next);
        }}
      />
      <Modal
        title={`Установить категорию для ${applicableSelectedIds.length} ${plural(applicableSelectedIds.length, 'задачи', 'задач', 'задач')}`}
        open={bulkModalOpen}
        onCancel={() => { setBulkModalOpen(false); setBulkCategory(undefined); }}
        width={620}
        footer={[
          <Button key="cancel" onClick={() => { setBulkModalOpen(false); setBulkCategory(undefined); }}>
            Отмена
          </Button>,
          <Popconfirm
            key="reset"
            title="Сбросить категорию?"
            description={`Категория снимется у ${applicableSelectedIds.length} ${plural(applicableSelectedIds.length, 'отмеченной задачи', 'отмеченных задач', 'отмеченных задач')} и всех их подзадач — они вернутся в «К разбору».`}
            okText="Сбросить"
            cancelText="Отмена"
            onConfirm={applyBulkReset}
          >
            <Button danger loading={batchCategoryMut.isPending && bulkMode === 'reset'}>
              Сбросить категорию
            </Button>
          </Popconfirm>,
          <Button
            key="empty"
            disabled={!bulkCategory}
            loading={batchCategoryMut.isPending && bulkMode === 'empty'}
            onClick={() => applyBulkCategory(false)}
          >
            Назначить для пустых
          </Button>,
          <Button
            key="all"
            type="primary"
            disabled={!bulkCategory}
            loading={batchCategoryMut.isPending && bulkMode === 'all'}
            onClick={() => applyBulkCategory(true)}
          >
            Назначить для всех
          </Button>,
        ]}
      >
        <Text type="secondary">
          Категория будет применена и сразу подтверждена.
          <br />
          <b>Для всех</b> — категорию получит вся ветка, включая подзадачи со своей
          категорией и вернувшиеся на переподтверждение после переезда.
          <br />
          <b>Для пустых</b> — только задачи без своей категории; подзадачи с уже
          выбранной категорией останутся как есть.
          {selectedIds.length > applicableSelectedIds.length && (
            <>
              <br />
              Контекстные строки (родители вне фильтра команды) пропускаются — отмечено
              {' '}{selectedIds.length - applicableSelectedIds.length}, категорию получат {applicableSelectedIds.length}.
            </>
          )}
        </Text>
        <div style={{ marginTop: 12 }}>
          {quick ? (
            <CategoryPicker storageKey={historyKey} placeholder="Выберите категорию"
              value={bulkCategory} onChange={setBulkCategory} options={categoryOptions} />
          ) : (
            <Select
              placeholder="Выберите категорию"
              value={bulkCategory}
              onChange={setBulkCategory}
              showSearch
              optionFilterProp="label"
              style={{ width: '100%' }}
              options={categoryOptions}
            />
          )}
        </div>
      </Modal>
    </Space>
  );
}
