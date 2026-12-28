/** Сортировка строк сценария по колонке — только вид на экране, ручной порядок не меняется. */
import type { AllocationResponse } from '../types/api';
import { effectiveEstimate } from './allocationEstimates';
import { foldOpo } from './opo';
import { projectRowTotals } from './planning';
import { groupNames, projectGroupIds, type GroupOption } from './projectGroups';

export type RowSort = { key: string; dir: 'asc' | 'desc' };
export type SortColumn = { key: string; label: string };
/** Строка списка: одна задача либо проект из старого утверждения, собранный из этапов. */
export type SortRow = { project?: { key: string; title: string }; included: boolean; items: AllocationResponse[] };
export type SortContext = { opoOff: boolean; groups: readonly GroupOption[] };

const COLUMNS: SortColumn[] = [
  { key: 'included', label: 'Включено' },
  { key: 'priority', label: 'Приоритет' },
  { key: 'title', label: 'Идея' },
  { key: 'key', label: 'Ключ' },
  { key: 'status', label: 'Статус' },
  { key: 'analyst', label: 'Аналитик' },
  { key: 'developer', label: 'Разработчик' },
  { key: 'group', label: 'Группа' },
  { key: 'customer', label: 'Заказчик' },
  { key: 'an', label: 'АН' },
  { key: 'dev', label: 'ПР' },
  { key: 'qa', label: 'ТС' },
  { key: 'opo', label: 'ОПЭ' },
  { key: 'total', label: 'Всего часов' },
];

/** Колонки часов по ролям в шапке: ключ сортировки и подпись. Без ОПЭ — первые три. */
export const ROLE_HEADS = [['an', 'АН'], ['dev', 'ПР'], ['qa', 'ТС'], ['opo', 'ОПЭ']] as const;

export const financeSortKey = (field: string) => 'finance:' + field;

/** Колонки, которые сейчас есть на экране: по скрытой колонке сортировки нет. */
export function sortColumns(hasGroups: boolean, opoOff: boolean, finance: readonly SortColumn[]): SortColumn[] {
  return [
    ...COLUMNS.filter(c => (c.key !== 'group' || hasGroups) && (c.key !== 'opo' || !opoOff)),
    ...finance.map(f => ({ key: financeSortKey(f.key), label: f.label })),
  ];
}

/** Щелчок по заголовку: по возрастанию, по убыванию, выключено. Другая колонка начинает с возрастания. */
export function nextSort(current: RowSort | null, key: string): RowSort | null {
  if (!current || current.key !== key) return { key, dir: 'asc' };
  return current.dir === 'asc' ? { key, dir: 'desc' } : null;
}

// Статус — по ходу работы: к выполнению, в работе, готово; внутри — по названию.
const STATUS_RANK: Record<string, number> = { new: 0, indeterminate: 1, done: 2 };
const text = (value: string | null | undefined) => value?.trim() || null;

/** Значение ячейки для сравнения. null — пусто. У проекта из этапов — то же, что показано в его строке. */
export function sortValue(row: SortRow, key: string, ctx: SortContext): string | number | null {
  const a = row.items[0];
  const project = row.project ? projectRowTotals(row.items, ctx.opoOff) : null;
  const hours = () => {
    if (project) return project;
    const raw = effectiveEstimate(a);
    const e = ctx.opoOff ? foldOpo(raw, a.opo_analyst_ratio) : raw;
    return { ...e, total: e.analyst + e.dev + e.qa + e.opo };
  };
  switch (key) {
    case 'included': return row.included ? 0 : 1;
    case 'priority': return a.priority ?? null;
    case 'title': return text(row.project?.title ?? a.title);
    case 'key': return text(row.project?.key ?? a.jira_key);
    case 'status': return project || !a.status ? null : `${STATUS_RANK[a.status_category ?? ''] ?? 3} ${a.status}`;
    case 'analyst': return text(project ? project.analystName : a.assignee_display_name);
    case 'developer': return text(project ? project.developer : a.developer_display_name);
    case 'customer': return text(project ? project.customer : a.customer);
    case 'group': return text(groupNames([...new Set(row.items.flatMap(projectGroupIds))], ctx.groups));
    case 'an': return hours().analyst;
    case 'dev': return hours().dev;
    case 'qa': return hours().qa;
    case 'opo': return hours().opo;
    case 'total': return hours().total;
    default:
      return !project && key.startsWith('finance:') ? a.finance?.[key.slice(8)] ?? null : null;
  }
}

// numeric: RFA-5 раньше RFA-12.
const collator = new Intl.Collator('ru', { sensitivity: 'base', numeric: true });

/** Пустые значения всегда в конце, при равных сохраняется исходный порядок. */
export function sortRows<R extends SortRow>(rows: R[], sort: RowSort | null, ctx: SortContext): R[] {
  if (!sort) return rows;
  const sign = sort.dir === 'asc' ? 1 : -1;
  return rows
    .map((row, index) => ({ row, index, v: sortValue(row, sort.key, ctx) }))
    .sort((x, y) => {
      if (x.v === null || y.v === null) return Number(x.v === null) - Number(y.v === null) || x.index - y.index;
      const cmp = typeof x.v === 'number' ? x.v - Number(y.v) : collator.compare(x.v, String(y.v));
      return sign * cmp || x.index - y.index;
    })
    .map((e) => e.row);
}

/** Порядок, зафиксированный в момент сортировки. Строки, которых тогда не было, — в конце, в исходном порядке. */
export function orderByIds<R extends SortRow>(rows: R[], ids: readonly string[]): R[] {
  const place = new Map(ids.map((id, i) => [id, i]));
  const at = (row: R) => Math.min(...row.items.map(a => place.get(a.id) ?? Infinity));
  return rows
    .map((row, index) => ({ row, index, at: at(row) }))
    // Infinity - Infinity = NaN: обе строки новые, решает исходный порядок.
    .sort((x, y) => (x.at - y.at) || x.index - y.index)
    .map((e) => e.row);
}
