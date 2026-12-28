import { useMemo, useState } from 'react';
import { ReloadOutlined, SettingOutlined } from '@ant-design/icons';
import {
  Button, Card, Checkbox, Dropdown, Segmented, Space, Switch, Table, Tag, Tooltip, Typography,
} from 'antd';
import type { MenuProps } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import {
  roundHours, type DeskDeveloper, type DeskIssue, type FlagCode,
} from '../../api/teamDesk';
import { FlagList } from './FlagChip';
import { SYNC_BLOCKED_TEXT } from '../../utils/syncBlocked';
import { HoursScale } from './HoursScale';
import { IssueKey, StatusTag } from './IssueCells';
import { DailyRateInput } from './DailyRateInput';
import { StatusCounters } from './StatusCounters';
import { inQueueScope, type QueueScope } from './queueFilter';
import { useStickyViewportHeight } from '../../hooks/useStickyViewportHeight';
import { plural } from '../../utils/plural';

interface Row extends Partial<DeskIssue> {
  rowKey: string;
  isGroup?: boolean;
  groupName?: string;
  groupCount?: number;
  groupInDev?: number;
  groupDeveloperId?: string;
  groupStatusCounts?: Record<string, number>;
  /** Имя, если подзадачу делает не владелец группы. */
  otherDeveloper?: string | null;
  children?: Row[];
}

interface Props {
  title: React.ReactNode;
  developers: DeskDeveloper[];
  issues: DeskIssue[];
  overrunPct: number;
  jiraBaseUrl?: string;
  /** bar — «факт / оценка» полосой, centered — недобор влево, перебор вправо. */
  scale?: 'bar' | 'centered';
  /** Оставить только задачи с этим признаком (и их родителей). */
  flagFilter?: FlagCode | null;
  /** Оставить только задачи в этом статусе (и их родителей). */
  statusFilter?: string | null;
  /** Оставить только одного разработчика — клик по карточке или строке сводки. */
  onlyDeveloper?: string | null;
  /** Разложенная строка очереди: оставить только её задачи. */
  queueScope?: QueueScope;
  /** Правка дневной нормы «резиновой» задачи; не задана — колонки нет. */
  onDailyRate?: (issueId: string, hours: number | null) => void;
  /** Пояснение слева от счётчика задач в шапке карточки. */
  hint?: string;
  /** Счётчики статусов в строке разработчика; пусто — не показывать. */
  statuses?: string[];
  statusGroups?: Record<string, string[]>;
  onStatusFilter?: (developerId: string, status: string | null) => void;
  /** Колонки, которые тимлид убрал с экрана. */
  hiddenColumns?: string[];
  /** Группировать по разработчикам; выключено — сплошной список. */
  groupByDeveloper?: boolean;
  /** Оставить задачи с этими спринтами (по последнему) и релизами. */
  sprintFilter?: string[];
  releaseFilter?: string[];
  /** Ширины колонок, растянутых мышкой. Пусто — ширина по умолчанию. */
  columnWidths?: Record<string, number>;
  onColumnWidthsChange?: (widths: Record<string, number>) => void;
  /** Настройка рабочего места: какие колонки показывать и группировать ли. */
  onHiddenColumnsChange?: (hidden: string[]) => void;
  onGroupByDeveloperChange?: (value: boolean) => void;
  /** Перечитать с Jira задачи, которые сейчас в списке. */
  onRefreshVisible?: (keys: string[]) => void;
  refreshing?: boolean;
  /** Обновление из Jira запрещено до завершения переезда — кнопка видна, но не нажимается. */
  refreshBlocked?: boolean;
  /** Встроено модулем раскладки (обложка): без карточки, шапка таблицы липкая, прокрутка внутри. */
  docked?: boolean;
  /** Встроенный модуль: свои органы в строке над таблицей (между группировкой и кнопками). */
  headExtra?: React.ReactNode;
}

/** Подписи колонок для настройки видимости. «Задача» не убирается. */
const COLUMN_LABELS: [string, string][] = [
  ['developer', 'Разработчик'],
  ['status', 'Статус'],
  ['sprint', 'Спринт'],
  ['release', 'Релиз'],
  ['est', 'Оценка'],
  ['daily_rate', 'DevForDay'],
  ['fact', 'Факт'],
  ['left', 'Осталось'],
  ['scale', 'Шкала'],
  ['days', 'Дней'],
  ['flags', 'Замечания'],
];

/** Значение колонки для сортировки. Пусто — строка уходит в конец. */
const SORT_VALUE: Record<string, (row: Row) => string | number | null> = {
  task: (r) => r.summary ?? '',
  developer: (r) => r.developer_name ?? '',
  status: (r) => r.status ?? '',
  sprint: (r) => r.sprint ?? '',
  release: (r) => r.release ?? '',
  est: (r) => r.est_hours ?? null,
  daily_rate: (r) => r.daily_rate ?? null,
  fact: (r) => r.fact_hours ?? null,
  left: (r) => (r.est_hours == null ? null : r.est_hours - (r.fact_hours ?? 0)),
  scale: (r) => (r.est_hours ? (r.fact_hours ?? 0) / r.est_hours : null),
  days: (r) => r.days_in_status ?? null,
  flags: (r) => r.flags?.length ?? 0,
};

type SortState = { key: string; order: 'ascend' | 'descend' } | null;

/**
 * Сколько строк на экране (люди + задачи + раскрытые подзадачи) список
 * рисует целиком. Строка — около 55 элементов страницы: 300 строк — это
 * ~16 тыс. элементов, браузер рисует их за доли секунды, а обычные срезы
 * («Открытые сейчас», «Проблемы вперёд») укладываются с запасом. В «Все
 * задачи» строк тысячи — полная отрисовка съедала гигабайты памяти, поэтому
 * выше порога таблица рисует только видимые строки. Ниже порога — обычный
 * список: работают поиск браузера, выделение и копирование, переход по Tab.
 */
export const VIRTUAL_ROW_THRESHOLD = 300;
/**
 * Большой список листается внутри себя. Высота — доля экрана, а не весь
 * экран: иначе колесо мыши крутит только список и блоки под ним недостижимы.
 */
const LIST_VIEWPORT_SHARE = 0.6;
/** Встроенный модуль обложки: высота шапки таблицы над большим списком. */
const DOCKED_HEAD_HEIGHT = 32;
/** Без растянутых колонок «Задача» забирает остаток ширины, но не уже этого. */
const TASK_MIN_WIDTH = 320;

interface HeaderCellProps extends React.ThHTMLAttributes<HTMLTableCellElement> {
  columnKey?: string;
  columnWidth?: number;
  /** Пока тянут: ширина на экране, не чаще раза за кадр. */
  onResizing?: (key: string, width: number) => void;
  /** Вызывается один раз — когда кнопку мыши отпустили. */
  onResized?: (key: string, width: number) => void;
}

/** Заголовок колонки с «ручкой» справа: тянешь мышкой — меняется ширина. */
function ResizableHeaderCell({
  columnKey, columnWidth, onResizing, onResized, children, ...rest
}: HeaderCellProps) {
  if (!columnKey || !onResized) return <th {...rest}>{children}</th>;
  const startDrag = (e: React.MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const cell = (e.currentTarget as HTMLElement).closest('th');
    if (!cell) return;
    const startX = e.clientX;
    const startWidth = columnWidth ?? cell.getBoundingClientRect().width;
    let latest = startWidth;
    let frame = 0;
    const move = (ev: MouseEvent) => {
      // Меньше 60 не даём: заголовок перестаёт читаться.
      latest = Math.max(60, Math.round(startWidth + ev.clientX - startX));
      // Дерево задач не пересобирается, а большой список рисует только
      // видимые строки, поэтому ширину можно менять на экране сразу — но не
      // чаще раза за кадр.
      if (!frame) {
        frame = requestAnimationFrame(() => {
          frame = 0;
          onResizing?.(columnKey, latest);
        });
      }
    };
    const stop = () => {
      cancelAnimationFrame(frame);
      document.removeEventListener('mousemove', move);
      document.removeEventListener('mouseup', stop);
      onResized(columnKey, latest);
    };
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', stop);
  };
  return (
    <th {...rest} style={{ ...rest.style, position: 'relative' }}>
      {children}
      <span
        onMouseDown={startDrag}
        onClick={(e) => e.stopPropagation()}
        style={{
          // Держим ручку внутри ячейки: у колонок с обрезкой края скрыты.
          position: 'absolute', top: 0, right: 0, bottom: 0, width: 8,
          cursor: 'col-resize', zIndex: 1, touchAction: 'none',
        }}
      />
    </th>
  );
}

/** Сортировка задач внутри уровня; подзадачи сортируются тем же порядком. */
function sortRows(rows: Row[], sort: SortState): Row[] {
  if (!sort || !SORT_VALUE[sort.key]) return rows;
  const value = SORT_VALUE[sort.key];
  const sign = sort.order === 'descend' ? -1 : 1;
  const sorted = [...rows].sort((a, b) => {
    const va = value(a);
    const vb = value(b);
    // Пустые значения всегда внизу — иначе «по оценке» сверху окажутся прочерки.
    if (va == null || va === '') return vb == null || vb === '' ? 0 : 1;
    if (vb == null || vb === '') return -1;
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * sign;
    return String(va).localeCompare(String(vb), 'ru') * sign;
  });
  return sorted.map((row) =>
    row.children ? { ...row, children: sortRows(row.children, sort) } : row,
  );
}

/**
 * Список задач, сгруппированный по разработчикам. Одна и та же таблица во всех
 * трёх раскладках: колонки «Разработчик» нет — имя стоит в строке группы.
 */
export function GroupedIssues({
  title, developers, issues, overrunPct, jiraBaseUrl,
  scale = 'bar', flagFilter = null, statusFilter = null,
  onlyDeveloper = null, queueScope = null, onDailyRate, hint = '',
  statuses = [], statusGroups, onStatusFilter,
  hiddenColumns = [], groupByDeveloper = true,
  sprintFilter = [], releaseFilter = [],
  columnWidths = {}, onColumnWidthsChange,
  onHiddenColumnsChange, onGroupByDeveloperChange, onRefreshVisible, refreshing = false, refreshBlocked = false,
  docked = false,
  headExtra,
}: Props) {
  const [sort, setSort] = useState<SortState>(null);
  // Пока тянут мышкой, ширина живёт на экране; в профиль уходит один раз,
  // когда кнопку отпустили — иначе на каждый пиксель шёл бы запрос.
  const [draggedWidths, setDraggedWidths] = useState<Record<string, number> | null>(null);
  // Нужна, чтобы при перетаскивании снять фактические размеры колонок
  // и чтобы померить высоту видимой области под большой список.
  const [tableEl, setTableEl] = useState<HTMLDivElement | null>(null);
  const widths = draggedWidths ?? columnWidths;
  // Люди развёрнуты по умолчанию, задачи — свёрнуты; здесь только отклонения
  // от этого правила, чтобы не пересобирать состояние на каждой загрузке.
  const [toggled, setToggled] = useState<Set<string>>(new Set());
  const toggle = (key: string) =>
    setToggled((prev) => {
      const next = new Set(prev);
      if (!next.delete(key)) next.add(key);
      return next;
    });

  // Сборка дерева — один проход по всем задачам среза. Ширина колонки и
  // раскрытие строк его не меняют: пересобираем только при смене данных,
  // отборов или сортировки.
  const { data, visibleKeys, shown, expandableKeys } = useMemo(() => {
    const childrenOf = new Map<string, DeskIssue[]>();
    const ids = new Set(issues.map((i) => i.id));
    issues.forEach((issue) => {
      if (issue.parent_id && ids.has(issue.parent_id)) {
        const list = childrenOf.get(issue.parent_id) ?? [];
        list.push(issue);
        childrenOf.set(issue.parent_id, list);
      }
    });

    // Фильтры складываются: строка остаётся, если под оба условия попадает она
    // сама либо её подзадача — иначе подзадача осталась бы без родителя.
    const hit = (issue: DeskIssue): boolean =>
      (!flagFilter || issue.flags.includes(flagFilter)) &&
      (!statusFilter || issue.status === statusFilter) &&
      (!sprintFilter.length || (!!issue.sprint && sprintFilter.includes(issue.sprint))) &&
      (!releaseFilter.length || (!!issue.release && releaseFilter.includes(issue.release))) &&
      inQueueScope(issue, queueScope);

    const matches = (issue: DeskIssue): boolean =>
      hit(issue) || (childrenOf.get(issue.id) ?? []).some(hit);

    const toRow = (issue: DeskIssue, ownerId?: string | null): Row => {
      const kids = (childrenOf.get(issue.id) ?? []).map((kid) => toRow(kid, ownerId));
      return {
        ...issue,
        rowKey: issue.id,
        otherDeveloper:
          ownerId && issue.developer_id && issue.developer_id !== ownerId
            ? issue.developer_name
            : null,
        children: kids.length ? kids : undefined,
      };
    };

    // Подзадача — отдельная работа стоит под родителем, но задачей считается
    // сама: в «N задач» человека она идёт наравне с верхними строками.
    const separateInside = (rows: Row[] = []): number =>
      rows.reduce(
        (n, r) => n + (r.is_separate_subtask ? 1 : 0) + separateInside(r.children),
        0,
      );

    const data: Row[] = [];
    if (groupByDeveloper) {
      developers
        .filter((dev) => !onlyDeveloper || dev.developer_id === onlyDeveloper)
        .forEach((dev) => {
          const own = issues
            .filter(
              (i) => i.developer_id === dev.developer_id && !(i.parent_id && ids.has(i.parent_id)),
            )
            .filter(matches);
          if (!own.length) return;
          const rows = sortRows(own.map((i) => toRow(i, dev.developer_id)), sort);
          data.push({
            rowKey: `group-${dev.developer_id}`,
            isGroup: true,
            groupName: dev.display_name ?? 'Без имени',
            groupCount: own.length + rows.reduce((n, r) => n + separateInside(r.children), 0),
            groupInDev: dev.in_dev,
            groupDeveloperId: dev.developer_id,
            groupStatusCounts: dev.status_counts ?? {},
            est_hours: dev.est_hours,
            fact_hours: dev.fact_hours,
            children: rows,
          });
        });
    } else {
      // Сплошной список: группировка по людям выключена, сортировка идёт по
      // всем задачам сразу, а имя разработчика показывается колонкой.
      const flat = issues
        .filter((i) => !(i.parent_id && ids.has(i.parent_id)))
        .filter((i) => !onlyDeveloper || i.developer_id === onlyDeveloper)
        .filter(matches)
        .map((i) => toRow(i, null));
      data.push(...sortRows(flat, sort));
    }

    const countRows = (rows: Row[]): number =>
      rows.reduce(
        (n, row) => n + (row.isGroup ? 0 : 1) + countRows(row.children ?? []),
        0,
      );
    // Ключи задач на экране — их и перечитываем по кнопке.
    const collectKeys = (rows: Row[]): string[] =>
      rows.flatMap((row) => [
        ...(row.isGroup || !row.key ? [] : [row.key]),
        ...collectKeys(row.children ?? []),
      ]);
    const visibleKeys = collectKeys(data);

    const shown = groupByDeveloper
      ? data.reduce((n, g) => n + (g.groupCount ?? 0), 0)
      : countRows(data);

    const expandableKeys: string[] = [];
    const collect = (rows: Row[]) =>
      rows.forEach((row) => {
        if (row.children?.length) {
          expandableKeys.push(row.rowKey);
          collect(row.children);
        }
      });
    collect(data);
    return { data, visibleKeys, shown, expandableKeys };
  }, [
    issues, developers, groupByDeveloper, onlyDeveloper, sort,
    flagFilter, statusFilter, sprintFilter, releaseFilter, queueScope,
  ]);
  const expandedRowKeys = expandableKeys.filter(
    (key) => key.startsWith('group-') !== toggled.has(key),
  );
  // Строки, которые таблица нарисовала бы целиком: свёрнутые ветки не в счёт.
  const expanded = new Set(expandedRowKeys);
  const countRendered = (rows: Row[]): number =>
    rows.reduce(
      (n, row) =>
        n + 1 + (row.children && expanded.has(row.rowKey) ? countRendered(row.children) : 0),
      0,
    );
  const virtual = countRendered(data) > VIRTUAL_ROW_THRESHOLD;
  // Встроенный модуль обложки листается сам: список занимает весь его экран, кроме шапки таблицы.
  const viewportHeight = useStickyViewportHeight(virtual ? tableEl : null, docked ? DOCKED_HEAD_HEIGHT : 0);
  const listHeight = viewportHeight
    ? Math.round(viewportHeight * (docked ? 1 : LIST_VIEWPORT_SHARE))
    : 600;

  const allColumns: ColumnsType<Row> = [
    {
      title: 'Задача',
      key: 'task',
      render: (_, row) =>
        row.isGroup ? (
          <>
            <Typography.Text strong>
              {row.groupName}{' '}
              <Typography.Text type="secondary" style={{ fontWeight: 400 }}>
                · {row.groupCount} {plural(row.groupCount ?? 0, 'задача', 'задачи', 'задач')} · {row.groupInDev} у него
              </Typography.Text>
            </Typography.Text>
            {statuses.length > 0 && (
              <div style={{ marginTop: 5 }}>
                <StatusCounters
                  counts={row.groupStatusCounts ?? {}}
                  statuses={statuses}
                  statusGroups={statusGroups}
                  selected={statusFilter}
                  onSelect={
                    onStatusFilter
                      ? (status) => onStatusFilter(row.groupDeveloperId!, status)
                      : undefined
                  }
                />
              </div>
            )}
          </>
        ) : (
          // Ключ отдельной колонкой внутри ячейки: перенос длинного названия
          // начинается под первой строкой названия, а не под ключом.
          <span style={{ display: 'flex', alignItems: 'flex-start', gap: 6 }}>
            <span style={{ flex: '0 0 auto', whiteSpace: 'nowrap' }}>
              <IssueKey issueKey={row.key!} jiraBaseUrl={jiraBaseUrl} />
            </span>
            <span style={{ minWidth: 0 }}>
            {row.summary}
            {row.is_analysis && <Tag style={{ marginLeft: 6 }}>тех. анализ</Tag>}
            {row.is_separate_subtask && (
              <Tooltip title="Подзадача считается отдельной задачей: её часы не идут в факт основной задачи, оценка не обязательна">
                <Tag style={{ marginLeft: 6 }}>отдельная работа</Tag>
              </Tooltip>
            )}
            {row.daily_rate ? (
              <Tooltip title={`В очередь идёт по ${row.daily_rate} ч в день, а не весь остаток`}>
                <Tag color="geekblue" style={{ marginLeft: 6 }}>резиновая</Tag>
              </Tooltip>
            ) : null}
            {row.otherDeveloper && (
              <Typography.Text type="secondary"> · {row.otherDeveloper}</Typography.Text>
            )}
            </span>
          </span>
        ),
    },
    ...(groupByDeveloper
      ? []
      : [{
          title: 'Разработчик',
          key: 'developer',
          width: 140,
          ellipsis: true,
          render: (_: unknown, row: Row) => row.developer_name ?? '—',
        }]),
    {
      title: 'Статус',
      key: 'status',
      width: 150,
      ellipsis: true,
      render: (_, row) =>
        row.isGroup ? null : <StatusTag status={row.status!} group={row.status_group!} />,
    },
    {
      title: 'Спринт',
      key: 'sprint',
      width: 148,
      ellipsis: true,
      render: (_, row) => {
        if (row.isGroup || !row.sprint) return row.isGroup ? null : '—';
        // Задача переходящая — в колонке последний спринт, остальные подсказкой.
        const all = row.sprints ?? [];
        return (
          <Tooltip
            title={
              <div>
                {(all.length ? all : [row.sprint]).map((name) => (
                  <div key={name}>{name}</div>
                ))}
              </div>
            }
          >
            <span style={{ whiteSpace: 'nowrap' }}>
              <Tag style={{ marginInlineEnd: 0 }}>{row.sprint}</Tag>
              {all.length > 1 && (
                <Typography.Text type="secondary"> +{all.length - 1}</Typography.Text>
              )}
            </span>
          </Tooltip>
        );
      },
    },
    {
      title: 'Релиз',
      key: 'release',
      width: 132,
      ellipsis: true,
      render: (_, row) => {
        if (row.isGroup) return null;
        if (!row.release) return '—';
        return (
          <Tooltip title={row.release}>
            <Tag style={{ marginInlineEnd: 0 }}>{row.release}</Tag>
          </Tooltip>
        );
      },
    },
    { title: 'Оценка', key: 'est', width: 82, align: 'right',
      render: (_, row) => (row.est_hours == null ? '—' : roundHours(row.est_hours)) },
    ...(onDailyRate
      ? [{
          title: (
            <Tooltip title="Часов в день по «резиновой» задаче: в очередь пойдёт норма за настроенное число дней, а не весь остаток">
              <span style={{ borderBottom: '1px dotted var(--td-dotline, rgba(160,175,195,0.6))' }}>
                DevForDay
              </span>
            </Tooltip>
          ),
          key: 'daily_rate',
          width: 104,
          align: 'right' as const,
          render: (_: unknown, row: Row) =>
            row.isGroup ? null : (
              <DailyRateInput
                value={row.daily_rate ?? null}
                onCommit={(hours) => onDailyRate(row.id!, hours)}
              />
            ),
        }]
      : []),
    {
      title: 'Факт',
      key: 'fact',
      width: 76,
      align: 'right',
      render: (_, row) => {
        const hours = roundHours(row.fact_hours ?? 0);
        const people = row.fact_by_person ?? [];
        if (row.isGroup || !people.length) return hours;
        return (
          <Tooltip
            title={
              <div>
                {people.map((p) => (
                  <div key={p.name}>
                    {p.name}: {roundHours(p.hours)} ч
                  </div>
                ))}
                {(row.alien_hours ?? 0) > 0 && (
                  <div style={{ marginTop: 4, opacity: 0.75 }}>
                    Часы других разработчиков в факт не входят
                  </div>
                )}
              </div>
            }
          >
            <span style={{ borderBottom: '1px dotted var(--td-dotline, rgba(160,175,195,0.6))' }}>{hours}</span>
          </Tooltip>
        );
      },
    },
    {
      title: 'Осталось',
      key: 'left',
      // Ширина колонок теперь соблюдается точно: на 92 заголовок рвался посреди слова.
      width: 100,
      align: 'right',
      render: (_, row) => {
        if (row.est_hours == null) return '—';
        // Минус — перерасход: оценка исчерпана, работа продолжается.
        const left = roundHours(row.est_hours - (row.fact_hours ?? 0));
        return <span style={{ color: left < 0 ? 'var(--td-bad, #ff6b6b)' : undefined }}>{left}</span>;
      },
    },
    {
      title: scale === 'centered' ? 'Недобор / перебор' : 'Шкала',
      key: 'scale',
      width: 150,
      render: (_, row) => (
        <HoursScale
          fact={row.fact_hours ?? 0}
          est={row.est_hours ?? null}
          variant={scale}
          overrunPct={overrunPct}
        />
      ),
    },
    { title: 'Дней', key: 'days', width: 68, align: 'right',
      render: (_, row) => (row.isGroup ? null : row.days_in_status) },
    {
      title: 'Замечания',
      key: 'flags',
      width: 132,
      render: (_, row) =>
        row.isGroup ? null : (
          <FlagList
            issueId={row.id!}
            flags={row.flags ?? []}
            signatures={row.signatures ?? {}}
            reviewed={row.reviewed ?? []}
          />
        ),
    },
  ];

  // Сортируем сами: строки групп остаются на месте, порядок меняется только
  // у задач. Колонка «Задача» в сплошном списке сортируется по названию.

  const columns: ColumnsType<Row> = allColumns
    .filter((col) => !hiddenColumns.includes(String(col.key)))
    .map((col) => {
      const key = String(col.key);
      const width = widths[key] ?? (col.width as number | undefined);
      return {
        ...col,
        width,
        ...(SORT_VALUE[key]
          ? { sorter: true, sortOrder: sort?.key === key ? sort.order : null }
          : {}),
        ...(onColumnWidthsChange
          ? {
              onHeaderCell: () => ({
                columnKey: key,
                columnWidth: width,
                onResizing: resizeWidth,
                onResized: commitWidth,
              }) as React.HTMLAttributes<HTMLElement>,
            }
          : {}),
      };
    });
  // Соседние колонки фиксируем по их текущему размеру на экране: иначе при
  // первом растягивании они прыгнули бы с подогнанной ширины на исходную.
  function withWidth(key: string, width: number): Record<string, number> {
    const next: Record<string, number> = { ...widths };
    const cells = tableEl?.querySelectorAll('.ant-table-thead th');
    if (cells?.length) {
      const offset = cells.length - columns.length;
      columns.forEach((col, i) => {
        const cell = cells[i + offset] as HTMLElement | undefined;
        const colKey = String(col.key);
        if (cell && next[colKey] == null) {
          next[colKey] = Math.round(cell.getBoundingClientRect().width);
        }
      });
    }
    next[key] = width;
    return next;
  }
  // Пока тянут, ширина живёт только на экране.
  function resizeWidth(key: string, width: number) {
    setDraggedWidths(withWidth(key, width));
  }
  // Ширину запоминаем, когда кнопку отпустили.
  function commitWidth(key: string, width: number) {
    const next = withWidth(key, width);
    setDraggedWidths(next);
    onColumnWidthsChange?.(next);
  }

  // Ширины заданы руками — таблица больше не обязана влезать в экран,
  // и тогда появляется горизонтальная прокрутка.
  const resized = Object.keys(widths).length > 0;
  const columnMenuItems: MenuProps['items'] = [
    ...COLUMN_LABELS
      .filter(([key]) => key !== 'developer' || !groupByDeveloper)
      .map(([key, label]) => ({
        key,
        label: <Checkbox checked={!hiddenColumns.includes(key)}>{label}</Checkbox>,
      })),
    ...(onColumnWidthsChange && resized
      ? [
          { type: 'divider' as const, key: 'w-div' },
          { key: '__reset_widths__', label: 'Сбросить ширину колонок' },
        ]
      : []),
  ];
  const totalWidth = columns.reduce(
    (sum, col) => sum + ((col.width as number | undefined) ?? 160), 0,
  );
  // Без ручных ширин таблица по-прежнему ужимается под экран: колонки без
  // ширины («Задача») делят остаток. Прокрутка вбок — только если на узком
  // экране «Задаче» не осталось TASK_MIN_WIDTH.
  const fitWidth = columns.reduce(
    (sum, col) => sum + ((col.width as number | undefined) ?? TASK_MIN_WIDTH), 0,
  );

  // Группировка: в обложке — ряд клавиш «по людям | списком», в Aurora — переключатель.
  const groupToggle = onGroupByDeveloperChange && (docked ? (
    <Segmented
      size="small"
      value={groupByDeveloper ? 'people' : 'list'}
      onChange={(v) => onGroupByDeveloperChange(v === 'people')}
      options={[
        { label: 'по людям', value: 'people' },
        { label: 'списком', value: 'list' },
      ]}
    />
  ) : (
    <Tooltip title="Группировать задачи по разработчикам">
      <Switch
        size="small"
        checked={groupByDeveloper}
        onChange={onGroupByDeveloperChange}
        checkedChildren="по людям"
        unCheckedChildren="списком"
      />
    </Tooltip>
  ));

  const tools = (
    <>
          {onHiddenColumnsChange && (
            <Dropdown
              trigger={['click']}
              menu={{
                items: columnMenuItems,
                onClick: ({ key }) => {
                  if (key === '__reset_widths__') {
                    setDraggedWidths(null);
                    onColumnWidthsChange?.({});
                    return;
                  }
                  onHiddenColumnsChange(
                    hiddenColumns.includes(key)
                      ? hiddenColumns.filter((k) => k !== key)
                      : [...hiddenColumns, key],
                  );
                },
              }}
            >
              <Button size="small" icon={<SettingOutlined />}>Колонки</Button>
            </Dropdown>
          )}
          {onRefreshVisible && (
            <Tooltip title={refreshBlocked ? SYNC_BLOCKED_TEXT : 'Перечитать с Jira только задачи из этого списка'}>
              <Button
                size="small"
                icon={<ReloadOutlined />}
                loading={refreshing}
                disabled={refreshBlocked}
                onClick={() => onRefreshVisible(visibleKeys)}
              >
                Обновить видимые
              </Button>
            </Tooltip>
          )}
    </>
  );

  const table = (
      <div ref={setTableEl}>
      <Table<Row>
        size="small"
        rowKey="rowKey"
        dataSource={data}
        columns={columns}
        pagination={false}
        // Большой список: рисуются только строки в видимой области — на
        // тысячах задач иначе браузеру не хватало памяти. Шапка остаётся на месте.
        virtual={virtual}
        onChange={(_p, _f, sorter) => {
          const single = Array.isArray(sorter) ? sorter[0] : sorter;
          const key = single?.columnKey ? String(single.columnKey) : null;
          setSort(key && single?.order ? { key, order: single.order } : null);
        }}
        // По умолчанию таблица ужимается под ширину экрана, длинные значения
        // обрезаются многоточием с подсказкой; вбок листается, только если
        // «Задаче» не осталось TASK_MIN_WIDTH — иначе название шло по букве
        // в строку. Колонки растянули мышкой — уважаем их ширину.
        // Вниз листается внутри себя только большой список.
        tableLayout={resized ? 'fixed' : undefined}
        scroll={{
          x: resized ? totalWidth : fitWidth,
          ...(virtual ? { y: listHeight } : {}),
        }}
        components={
          onColumnWidthsChange
            ? { header: { cell: ResizableHeaderCell } }
            : undefined
        }
        expandable={{
          expandedRowKeys,
          onExpand: (_, row) => toggle(row.rowKey),
        }}
        onRow={(row) =>
          row.isGroup
            ? { onClick: () => toggle(row.rowKey), style: { cursor: 'pointer' } }
            : {}
        }
        sticky={docked || undefined}
      />
      </div>
  );

  if (docked) {
    return (
      <section className="pm td-issues" aria-label="Задачи">
        <div className="pm-head">
          {title}
          <span className="pc-count">{shown} {plural(shown, 'задача', 'задачи', 'задач')}</span>
          {hint && <span className="td-hint">{hint}</span>}
          {virtual && <span className="td-hint">список большой — показываются только видимые строки</span>}
          {groupToggle}
          {headExtra}
          <span className="pm-push td-tools">{tools}</span>
        </div>
        <div className="pm-screen td-issues-screen">{table}</div>
      </section>
    );
  }

  return (
    <Card
      size="small"
      title={title}
      extra={
        <Space size="small">
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {hint ? `${hint} · ` : ''}{shown} {plural(shown, 'задача', 'задачи', 'задач')}
          </Typography.Text>
          {groupToggle}
          {tools}
        </Space>
      }
    >
      {virtual && (
        <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginBottom: 8 }}>
          Список большой — показываются только видимые строки; для поиска используйте фильтры
        </Typography.Text>
      )}
      {table}
    </Card>
  );
}
