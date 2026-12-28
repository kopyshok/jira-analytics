// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { api } from '../api/client';
import type { AllocationResponse } from '../types/api';
import { usePatchAllocation, usePatchRowPriority, useScenarioAllocations } from './usePlanning';
import { useEventStream } from './useEventStream';

vi.mock('../api/client', () => ({ api: { get: vi.fn(), patch: vi.fn() }, BASE_URL: '' }));
vi.mock('antd', () => ({ App: { useApp: () => ({ notification: { error: vi.fn() } }) } }));
vi.mock('./useAuth', () => ({ useAuth: () => ({ user: true }) }));

const rows = ['a', 'b'].map(id => ({
  id, scenario_id: 's', included: false, planned_hours: 0, project_priority: true,
  has_children_in_backlog: true, multi_team_progress: { total: 3, taken: 1 },
} as unknown as AllocationResponse));
const key = ['planning', 'allocations', 's'];
function open() {
  let stream: EventSource;
  vi.stubGlobal('EventSource', class {
    constructor() { stream = this as unknown as EventSource; }
    close() {}
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(key, rows);
  vi.mocked(api.get).mockResolvedValue(rows);
  const { result } = renderHook(() => {
    useEventStream();
    const allocations = useScenarioAllocations('s');
    return { change: usePatchAllocation('s').mutate, data: allocations.data, saving: allocations.isSaving };
  }, {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  const change = (id: string, value: boolean, lift = false) => act(() => {
    result.current.change({ scenarioId: 's', allocId: id, data: { included: value, lift } });
  });
  const event = (tab_id: string) => act(() => stream.onmessage!(new MessageEvent('message', {
    data: JSON.stringify({ type: 'entity_changed', entities: ['planning', 'backlog'],
      allocation_change: { scenario_id: 's', tab_id } }),
  })));
  return { qc, result, change, event };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it('галочка и собственное уведомление не перечитывают список и ресурс', async () => {
  const { change, event, result, qc } = open();
  qc.setQueryData(['planning', 'scenario', 's', 'summary'], { available: 30 });
  vi.mocked(api.patch).mockResolvedValue({ ...rows[1], included: true, planned_hours: 7,
    multi_team_progress: null, has_children_in_backlog: false });
  change('b', true, true);
  await waitFor(() => expect(qc.isMutating()).toBe(0));
  const body = vi.mocked(api.patch).mock.calls[0][1] as {tab_id: string};
  expect(body.tab_id).toMatch(/^[a-f0-9]{32}$/);
  event(body.tab_id);
  await waitFor(() => expect(result.current.data?.[0]).toMatchObject({
    ...rows[1], included: true, planned_hours: 7,
  }));
  expect(api.get).not.toHaveBeenCalled();
  expect(qc.getQueryState(['planning', 'scenario', 's', 'summary'])?.isInvalidated).toBe(false);
});

it('у коллеги обновляется один список, остальные сценарии и ресурс остаются на месте', async () => {
  const { event, qc, result } = open();
  qc.setQueryData(['planning', 'allocations', 'other'], []);
  qc.setQueryData(['planning', 'scenario', 's', 'resource'], {});
  vi.mocked(api.get).mockResolvedValue([{ ...rows[0], included: true }, rows[1]]);
  event('0'.repeat(32));
  await waitFor(() => expect(result.current.data?.[0].included).toBe(true));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(qc.getQueryState(['planning', 'allocations', 'other'])?.isInvalidated).toBe(false);
  expect(qc.getQueryState(['planning', 'scenario', 's', 'resource'])?.isInvalidated).toBe(false);
});

it('быстрые клики видны сразу и сохраняются в порядке нажатий', async () => {
  const { change, result, qc } = open();
  let resolve!: (row: unknown) => void;
  vi.mocked(api.patch).mockReturnValueOnce(new Promise(done => { resolve = done; }))
    .mockResolvedValueOnce({ ...rows[1], included: true, planned_hours: 9 })
    .mockResolvedValueOnce(rows[0]);
  change('a', true);
  await waitFor(() => expect(result.current.data?.[0].included).toBe(true));
  expect(result.current.saving).toBe(true);
  change('b', true);
  change('a', false);
  await waitFor(() => expect(result.current.data?.map(r => r.included)).toEqual([false, true]));
  expect(api.patch).toHaveBeenCalledTimes(1);
  resolve({ ...rows[0], included: true });
  await waitFor(() => expect(qc.isMutating()).toBe(0));
  expect(qc.getQueryData(key)).toMatchObject([rows[0], { ...rows[1], included: true, planned_hours: 9 }]);
  await waitFor(() => expect(result.current.saving).toBe(false));
  expect(api.get).not.toHaveBeenCalled();
});

it('после отказа сохраняет следующий клик и возвращает только отклонённую галочку', async () => {
  const { change, result, qc } = open();
  vi.mocked(api.patch).mockRejectedValueOnce(new Error('Проект закрыт'))
    .mockResolvedValueOnce({ ...rows[1], included: true, planned_hours: 8 });
  change('a', true);
  change('b', true);
  await waitFor(() => expect(qc.isMutating()).toBe(0));
  await waitFor(() => expect(result.current.data?.map(r => r.included)).toEqual([false, true]));
  expect(result.current.data?.[1].planned_hours).toBe(8);
});

it('приоритет проекта уходит как приоритет команды на квартал сценария, приоритет задачи — в саму задачу', async () => {
  const qc = new QueryClient();
  const { result } = renderHook(() => usePatchRowPriority('A', 2027, 1), {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  vi.mocked(api.patch).mockResolvedValue({});
  const row = { ...rows[0], jira_key: 'P-1', backlog_item_id: 'item' };
  await act(() => result.current(row, 5, 4));
  expect(api.patch).toHaveBeenLastCalledWith('/backlog/projects/P-1/priority',
    { team: 'A', year: 2027, quarter: 1, priority: 5, previous: 4 });
  await act(() => result.current({ ...row, project_priority: false }, 2, 5));
  expect(api.patch).toHaveBeenLastCalledWith('/backlog/item', { priority: 2 });
});
