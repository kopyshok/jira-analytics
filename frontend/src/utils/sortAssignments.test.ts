import { describe, expect, it } from 'vitest';
import type { AssignmentOut } from '../api/resourcePlanning';
import { sortAssignmentsByScenarioAssignee } from './sortAssignments';

const row = (item: string, name: string, project: string | null): AssignmentOut =>
  ({ id: item, backlog_item_id: item, scenario_assignee_name: name, project_key: project,
     phase: 'analyst', start_date: '2026-10-01', priority: null } as unknown as AssignmentOut);

describe('sortAssignmentsByScenarioAssignee', () => {
  it('внутри исполнителя берёт очередь расчёта, номер приоритета остаётся исходным', () => {
    const first = { ...row('a', 'Анна', null), priority: 1, queue_position: 1 };
    const last = { ...row('b', 'Анна', null), priority: 9, queue_position: 2 };
    expect(sortAssignmentsByScenarioAssignee([last, first]).map(a => a.priority)).toEqual([1, 9]);
    expect(sortAssignmentsByScenarioAssignee([{...first, queue_position: 3}, last]).map(a => a.priority)).toEqual([9, 1]);
  });
  it('этапы одного проекта идут подряд', () => {
    const out = sortAssignmentsByScenarioAssignee([
      row('delivery', 'Яна', 'RFA-1'), row('other', 'Борис', null), row('discovery', 'Анна', 'RFA-1'),
    ]).map(a => a.backlog_item_id);
    expect(out).toEqual(['discovery', 'delivery', 'other']);
  });
});
