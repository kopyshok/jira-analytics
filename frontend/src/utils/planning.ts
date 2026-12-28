import type { AllocationResponse } from '../types/api';
import { effectiveEstimate } from './allocationEstimates';
import { foldOpo } from './opo';
import { hasGroupSplit, projectGroupIds, sectionId, selectedGroupHours, type teamGroupFilter } from './projectGroups';

/** Сервер принимает полный порядок. Скрытые работы остаются на прежних местах. */
export function reorderVisibleIds(all: string[], visible: string[], from: string, to: string) {
  const source = visible.indexOf(from);
  const target = visible.indexOf(to);
  if (source < 0 || target < 0) return null;
  const moved = visible.slice();
  moved.splice(source, 1);
  moved.splice(target, 0, from);
  const slots = new Set(visible);
  let i = 0;
  return all.map(id => slots.has(id) ? moved[i++] : id);
}

function withGroupHours(item: AllocationResponse, hours: Record<string, number>): AllocationResponse {
  return {
    ...item,
    override_estimate_analyst_hours: hours.analyst,
    override_estimate_dev_hours: hours.dev,
    override_estimate_qa_hours: hours.qa,
    override_estimate_opo_hours: hours.opo,
  };
}

/** Видимые строки и часы. Состав утверждения и исходные оценки не меняются. */
export function visibleAllocations(items: AllocationResponse[], filter: ReturnType<typeof teamGroupFilter>) {
  if (!filter) return items;
  return items.filter(filter.matches).map(item => {
    const hours = selectedGroupHours(item, filter.ids);
    return hours ? withGroupHours(item, hours) : item;
  });
}

/** В списке проект один. В расчёте загрузки каждой группе достаются только её часы. */
export function allocationsByGroup(items: AllocationResponse[]): Record<string, AllocationResponse[]> {
  const result: Record<string, AllocationResponse[]> = {};
  for (const item of items) {
    if (hasGroupSplit(item)) {
      for (const id of projectGroupIds(item)) {
        (result[id] ??= []).push(withGroupHours(item, item.subgroup_hours![id]));
      }
    } else {
      (result[sectionId(item)] ??= []).push(item);
    }
  }
  return result;
}

/** Нужная роль без сотрудников тоже должна быть видна с доступными 0 ч. */
export function rolesWithDemand(roles: string[], demand: Record<string, number>) {
  return [...new Set([...roles, ...Object.keys(demand).filter(role => demand[role] > 0)])];
}

/** Утверждённые этапы одной секции — один проект в таблице и счётчиках. Часы считаются по исходным строкам. */
export function scenarioRows(
  items: AllocationResponse[],
  stages: ReadonlyMap<string, { parent: string; parent_title: string }>,
) {
  type Row = {
    key: string;
    project?: { key: string; title: string };
    included: boolean;
    items: AllocationResponse[];
  };
  const rows = new Map<string, Row>();
  for (const item of items) {
    const stage = item.jira_key && !item.project_priority ? stages.get(item.jira_key) : undefined;
    const key = stage?.parent ?? item.id;
    let row = rows.get(key);
    if (!row) {
      row = { key, project: stage && { key: stage.parent, title: stage.parent_title }, included: false, items: [] };
      rows.set(key, row);
    }
    row.items.push(item);
    row.included ||= item.included;
  }
  return [...rows.values()];
}

/** Значения строки проекта, утверждённого по этапам: часы — сумма отмеченных этапов, люди — через запятую. */
export function projectRowTotals(items: AllocationResponse[], opoOff: boolean) {
  const sum = { analyst: 0, dev: 0, qa: 0, opo: 0, included: false, priority: items[0]?.priority };
  for (const a of items) {
    if (!a.included) continue;
    const raw = effectiveEstimate(a);
    const e = opoOff ? foldOpo(raw, a.opo_analyst_ratio) : raw;
    sum.analyst += e.analyst; sum.dev += e.dev; sum.qa += e.qa; sum.opo += e.opo; sum.included = true;
  }
  const stages = sum.included ? items.filter(a => a.included) : items;
  const names = (field: 'assignee_display_name' | 'developer_display_name' | 'customer') =>
    [...new Set(stages.map(a => a[field]).filter(Boolean))].join(', ');
  return { ...sum, total: sum.analyst + sum.dev + sum.qa + sum.opo,
    analystName: names('assignee_display_name'), developer: names('developer_display_name'), customer: names('customer') };
}

/**
 * Возвращает дефицит по ролям: для ролей, где demand > avail, вернёт
 * положительное число часов недостачи. Роли без дефицита в результате
 * не присутствуют. Округляет до целого.
 *
 * @example
 *   computeDeficitByRole({ analyst: 100 }, { analyst: 120 }) // { analyst: 20 }
 *   computeDeficitByRole({ analyst: 100 }, { analyst: 80 })  // {}
 */
export function computeDeficitByRole(
  available: Record<string, number>,
  demand: Record<string, number>,
): Record<string, number> {
  const out: Record<string, number> = {};
  for (const role of Object.keys(demand)) {
    const used = demand[role] ?? 0;
    const remaining = (available[role] ?? 0) - used;
    if (remaining < 0) {
      out[role] = Math.round(-remaining);
    }
  }
  return out;
}

/** Считает потребность по ролям (аналитик/разработчик/тестировщик)
 *  на основе списка раскладок. Учитываются только включённые элементы.
 *  Повторяет логику backend _demand_by_role. */
export function demandByRole(allocations: AllocationResponse[]): Record<string, number> {
  const d = { analyst: 0, dev: 0, qa: 0 };
  for (const a of allocations) {
    if (!a.included) continue;
    const eff = effectiveEstimate(a);
    const r = a.opo_analyst_ratio ?? 0.5;
    d.analyst += eff.analyst + eff.opo * r;
    d.dev += eff.dev + eff.opo * (1 - r);
    d.qa += eff.qa;
  }
  return d;
}

type EmployeeLike = { employee_id: string; role: string | null; display_name: string };

const ANALYST_LIKE_ROLES = new Set(['analyst', 'RP', 'project_manager', 'consultant']);

/**
 * Персональная нагрузка по сотрудникам: {employee_id: часы}.
 *
 * Разработчик из колонки «Разработчик» получает часы разработки. Исполнитель
 * строки («Аналитик») — часы своего типа работ по роли: аналитик, РП и
 * консультант «закрывают» анализ, разработчик — разработку, тестировщик —
 * тестирование. Колонка «Разработчик» заполнена — исполнитель встаёт на
 * анализ при любой роли, а совпавший с разработчиком получает только
 * разработку (как в ресурсном плане). Остальные часы уходят в ролевые пулы.
 */
export function demandByEmployee(
  allocations: AllocationResponse[],
  employees: EmployeeLike[],
): Record<string, number> {
  const result: Record<string, number> = {};
  const add = (id: string, hours: number) => {
    result[id] = (result[id] ?? 0) + hours;
  };
  for (const alloc of allocations) {
    if (!alloc.included) continue;
    const eff = effectiveEstimate(alloc);
    const r = alloc.opo_analyst_ratio ?? 0.5;
    const analystPortion = eff.analyst + eff.opo * r;
    const devPortion = eff.dev + eff.opo * (1 - r);
    const devId = alloc.developer_employee_id;
    if (devId) add(devId, devPortion);

    let emp = alloc.assignee_employee_id
      ? employees.find((e) => e.employee_id === alloc.assignee_employee_id)
      : undefined;
    // Фолбэк: если у задачи нет связки employee_id, но есть display_name
    // (бывает, когда бэклог подтянул задачу из Jira без смапленного Employee),
    // ищем сотрудника по имени в команде сценария. Сопоставление толерантное:
    // сравниваем множества слов — порядок и лишние слова не мешают
    // («Копышков Николай» ↔ «Копышков Николай Сергеевич»).
    if (!alloc.assignee_employee_id && alloc.assignee_display_name) {
      const tokens = (s: string) =>
        new Set(s.toLowerCase().split(/\s+/).filter((t) => t.length >= 3));
      const need = tokens(alloc.assignee_display_name);
      if (need.size > 0) {
        emp = employees.find((e) => {
          const have = tokens(e.display_name);
          let hit = 0;
          for (const t of need) if (have.has(t)) hit += 1;
          return hit >= Math.min(2, need.size);
        });
      }
    }
    if (!emp?.role || emp.employee_id === devId) continue;
    const role = emp.role;
    const personalLoad =
      devId || ANALYST_LIKE_ROLES.has(role)
        ? analystPortion
        : role === 'dev'
          ? devPortion
          : role === 'qa'
            ? eff.qa
            : 0;
    add(emp.employee_id, personalLoad);
  }
  return result;
}

/**
 * Считает потребность по ролям с учётом исполнителя.
 *
 * Часы задачи всегда раскладываются по своим типам работы:
 *   - аналитический объём = ea + eo * r
 *   - программистский объём = ed + eo * (1 - r)
 *   - тестировочный объём = eq
 *
 * Особенность: если задача назначена на РП или Консультанта, аналитический
 * объём «закрывает» эта роль (на неё уходят часы аналитика), а часы
 * программиста и тестировщика по-прежнему идут в свои пулы.
 *
 * `countQa = false` — команда тестировщиков не учитывает: часы тестирования
 * в потребность не идут (см. `qaHoursOutside`).
 */
export function demandByAssigneeRole(
  allocations: AllocationResponse[],
  employees: EmployeeLike[],
  countQa = true,
): Record<string, number> {
  const d: Record<string, number> = {};
  for (const a of allocations) {
    if (!a.included) continue;
    const eff = effectiveEstimate(a);
    const r = a.opo_analyst_ratio ?? 0.5;

    const analystPortion = eff.analyst + eff.opo * r;
    const devPortion = eff.dev + eff.opo * (1 - r);
    const qaPortion = eff.qa;

    // Роль исполнителя: из пула команды или денормализованная (если ассигни вне
    // команды), либо разрешённая на бэке по имени из Jira.
    const emp = employees.find((e) => e.employee_id === a.assignee_employee_id);
    const role = emp?.role ?? a.assignee_role ?? null;
    const isAnalystSubstitute =
      role === 'RP' || role === 'project_manager' || role === 'consultant';
    const analystTarget = isAnalystSubstitute ? (role as string) : 'analyst';

    d[analystTarget] = (d[analystTarget] ?? 0) + analystPortion;
    d['dev'] = (d['dev'] ?? 0) + devPortion;
    if (countQa) d['qa'] = (d['qa'] ?? 0) + qaPortion;
  }
  return d;
}

/** Часы тестирования включённых работ — справочная строка «вне расчёта». */
export function qaHoursOutside(allocations: AllocationResponse[]): number {
  return allocations.reduce((sum, a) => sum + (a.included ? effectiveEstimate(a).qa : 0), 0);
}
