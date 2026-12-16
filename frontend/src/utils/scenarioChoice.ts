import type { ScenarioResponse } from '../types/api';
import { plural } from './plural';

export const scenarioStorageKey = 'planning_scenario_id';

/** У команды могут быть одноимённые черновики с разными оценками. */
export function scenarioLabel(plan: ScenarioResponse, plans: ScenarioResponse[]) {
  const same = plans.filter(p => p.team === plan.team && p.name === plan.name &&
    p.year === plan.year && p.quarter === plan.quarter);
  if (same.length < 2) return plan.name;
  const n = same.findIndex(p => p.id === plan.id) + 1;
  const c = plan.estimate_count;
  const count = c == null ? '' : ` · ${c} ${plural(c, 'оценка', 'оценки', 'оценок')}`;
  return `Вариант ${n}${count} · ${plan.name}`;
}

export function defaultScenario(plans: ScenarioResponse[]) {
  return plans.find(p => p.status === 'draft' && p.estimate_count)
    ?? plans.find(p => p.status === 'draft') ?? plans[0];
}
