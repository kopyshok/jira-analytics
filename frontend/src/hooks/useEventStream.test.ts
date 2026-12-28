import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { invalidateForEntities, invalidateForEntity } from './useEventStream';

function invalidatedKeys(entity: string) {
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, 'invalidateQueries').mockResolvedValue(undefined);
  invalidateForEntity(entity, qc);
  return spy.mock.calls.map(([filters]) => filters?.queryKey);
}

describe('invalidateForEntity', () => {
  it('смена группы у коллеги обновляет распределение сценария и диаграмму', () => {
    expect(invalidatedKeys('issues')).toEqual(expect.arrayContaining([['planning', 'allocations'], ['gantt']]));
  });

  it('правка ресурсного плана обновляет диаграмму, список планов, заблокированные периоды, кандидатов, качество и сравнение', () => {
    expect(invalidatedKeys('resource_planning')).toEqual([
      ['gantt'],
      ['resource-plans'],
      ['scheduled-blocks'],
      ['assignment-candidates'],
      ['plan-quality'],
      ['plan-diff'],
    ]);
  });
});

describe('invalidateForEntities', () => {
  it('у областей общие списки: каждый обновляется один раз, ни один не теряется', () => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries').mockResolvedValue(undefined);
    invalidateForEntities(['backlog', 'planning'], qc);
    const keys = spy.mock.calls.map(([filters]) => JSON.stringify(filters?.queryKey));
    expect(new Set(keys).size).toBe(keys.length);
    expect(new Set(keys)).toEqual(new Set(
      [...invalidatedKeys('backlog'), ...invalidatedKeys('planning')].map(key => JSON.stringify(key)),
    ));
  });
});

describe('invalidateForEntity — кандидаты', () => {
  it('кандидатов только помечает устаревшими: старый id фазы после пересчёта дал бы 404', () => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries').mockResolvedValue(undefined);
    invalidateForEntity('resource_planning', qc);
    const call = spy.mock.calls.find(([f]) => f?.queryKey?.[0] === 'assignment-candidates');
    expect(call?.[0]?.refetchType).toBe('none');
  });
});

describe('invalidateForEntity — сценарии, ресурсный план и диаграмма', () => {
  it('задачи обновляют открытый сценарий и диаграмму, но не весь planning', () => {
    const keys = invalidatedKeys('issues');
    expect(keys).toContainEqual(['planning', 'scenario']);
    expect(keys).toContainEqual(['gantt']);
    expect(keys).toContainEqual(['resource-plans']);
    expect(keys).not.toContainEqual(['planning']);
  });

  it('ёмкость обновляет ресурсный план и диаграмму', () => {
    const keys = invalidatedKeys('capacity');
    expect(keys).toContainEqual(['gantt']);
    expect(keys).toContainEqual(['resource-plans']);
  });
});

describe('invalidateForEntity — баланс часов', () => {
  it('сброс или отметка «оплачено» у коллеги обновляет виджет и окно сотрудника', () => {
    expect(invalidatedKeys('hours_balance')).toEqual([['dashboard', 'hours-balance']]);
  });
});
