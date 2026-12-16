import type { BacklogItemResponse as Row, ProjectGroupFields } from '../types/api';
import { addHours, total, type Hours } from '../hooks/useQuarterHours';

export type GroupOption = { value: string; label: string };
type GroupSelection = Pick<ProjectGroupFields, 'subgroup_ids'> & { subgroup_id?: string | null };
export const SHARED = '__shared__';

export function projectGroupIds(row: GroupSelection) {
  // Пустой список — явное снятие групп. У старых строк есть только subgroup_id.
  return row.subgroup_ids ?? (row.subgroup_id ? [row.subgroup_id] : []);
}

export function sectionId(item: GroupSelection): string {
  const ids = projectGroupIds(item);
  return ids.length > 1 ? SHARED : ids[0] ?? '';
}

export function groupNames(ids: string[], options: readonly GroupOption[]) {
  return ids.map(id => options.find(g => g.value === id)?.label ?? 'Группа удалена').join(', ');
}

export function roleValues(hours: Partial<Hours>): Hours {
  return { analyst: hours.analyst ?? 0, dev: hours.dev ?? 0, qa: hours.qa ?? 0, opo: hours.opo ?? 0 };
}

export function rowHours(row: Row): Hours {
  return {
    analyst: row.estimate_analyst_hours ?? 0, dev: row.estimate_dev_hours ?? 0,
    qa: row.estimate_qa_hours ?? 0, opo: row.estimate_opo_hours ?? 0,
  };
}

export function hasGroupSplit(row: GroupSelection & ProjectGroupFields) {
  const ids = projectGroupIds(row);
  return ids.length > 1 && ids.every(id => row.subgroup_hours?.[id]);
}

/** У сценария и плана команда одна. Группы соседних команд её не сужают. */
export function teamGroupFilter(selected: string[], groups: { id: string; name: string }[]) {
  if (!groups.length || !selected.length) return null;
  const known = new Map(groups.map(g => [g.id, g.name]));
  const ids = selected.filter(id => id === '__none__' || known.has(id));
  if (!ids.length) return null;
  return {
    ids,
    label: ids.map(id => known.get(id) ?? 'Без группы').join(', '),
    matches(row: GroupSelection) {
      const assigned = projectGroupIds(row).filter(id => known.has(id));
      return assigned.length ? assigned.some(id => ids.includes(id)) : ids.includes('__none__');
    },
  };
}

export function selectedGroupHours(row: GroupSelection & ProjectGroupFields, selected: string[]) {
  if (!selected.length || !hasGroupSplit(row)) return null;
  const ids = projectGroupIds(row).filter(id => selected.includes(id));
  return ids.length ? addHours(ids.map(id => roleValues(row.subgroup_hours![id]))) : null;
}

/** Меняем только показанные часы. Редактор открывает оценку команды целиком. */
export function visibleGroupHours(row: Row, selected: string[]): Row {
  const h = selectedGroupHours(row, selected);
  if (!h) return row;
  return { ...row, estimate_analyst_hours: h.analyst, estimate_dev_hours: h.dev,
    estimate_qa_hours: h.qa, estimate_opo_hours: h.opo, estimate_hours: total(h) };
}
