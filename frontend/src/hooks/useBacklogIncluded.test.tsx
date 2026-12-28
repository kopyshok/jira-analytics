// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { api } from '../api/client';
import type { BacklogItemResponse } from '../types/api';
import { useBacklogItems, useSetBacklogIncluded, useSetProjectIncluded } from './useBacklog';
import { useEventStream } from './useEventStream';

vi.mock('../api/client', () => ({ api: { get: vi.fn(), patch: vi.fn() }, BASE_URL: '' }));
vi.mock('./useAuth', () => ({ useAuth: () => ({ user: true }) }));

const rows = [
  { id: 'p', jira_key: 'P-1', project_included: true, included_in_planning: true },
  { id: 'task', jira_key: 'I-1', included_in_planning: true },
] as unknown as BacklogItemResponse[];
const key = ['backlog', 'active', 'А', undefined, 2027, 1];
const never = new Promise<never>(() => {});

function open() {
  let stream: EventSource;
  vi.stubGlobal('EventSource', class {
    constructor() { stream = this as unknown as EventSource; }
    close() {}
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  qc.setQueryData(key, rows);
  const onError = vi.fn();
  const { result } = renderHook(() => {
    useEventStream();
    return {
      rows: useBacklogItems('active', 2027, 1, 'А').data,
      project: useSetProjectIncluded(onError).mutate,
      task: useSetBacklogIncluded(onError).mutate,
    };
  }, {
    wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
  });
  const event = (tab_id: string) => act(() => stream.onmessage!(new MessageEvent('message', {
    data: JSON.stringify({ type: 'entity_changed', entities: ['backlog', 'planning'], tab_id }),
  })));
  return { qc, result, event, onError };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it('проект выключается сразу и не ждёт, пока экран перечитает списки', async () => {
  const { qc, result } = open();
  let saved!: (value: unknown) => void;
  vi.mocked(api.patch).mockReturnValue(new Promise(done => { saved = done; }));
  vi.mocked(api.get).mockReturnValue(never);
  act(() => result.current.project({ key: 'P-1', team: 'А', included: false }));
  await waitFor(() => expect(result.current.rows?.[0]).toMatchObject({ project_included: false, included_in_planning: false }));
  expect(result.current.rows?.[1]).toBe(rows[1]);
  saved({ included: false });
  // Списки ещё грузятся (ответа нет), а сохранение уже завершено.
  await waitFor(() => expect(qc.isMutating()).toBe(0));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(result.current.rows?.[0].project_included).toBe(false);
});

it('загрузка списка, начатая до клика, не возвращает переключатель назад', async () => {
  const { qc, result } = open();
  let loaded!: (value: unknown) => void;
  vi.mocked(api.get).mockReturnValue(new Promise(done => { loaded = done; }));
  vi.mocked(api.patch).mockReturnValue(never);
  // Список уже перечитывается после предыдущего переключения — в ответе старое значение.
  act(() => { qc.invalidateQueries({ queryKey: ['backlog'] }); });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  act(() => result.current.project({ key: 'P-1', team: 'А', included: false }));
  await waitFor(() => expect(result.current.rows?.[0].project_included).toBe(false));
  loaded(rows);
  await waitFor(() => expect(qc.isFetching()).toBe(0));
  expect(result.current.rows?.[0].project_included).toBe(false);
});

it('своё уведомление не перечитывает экран второй раз, чужое — ровно один раз', async () => {
  const { qc, result, event } = open();
  vi.mocked(api.patch).mockResolvedValue({ id: 'task', included_in_planning: false });
  vi.mocked(api.get).mockResolvedValue([rows[0], { ...rows[1], included_in_planning: false }]);
  act(() => result.current.task({ id: 'task', included: false }));
  await waitFor(() => expect(qc.isMutating()).toBe(0));
  await waitFor(() => expect(qc.isFetching()).toBe(0));
  expect(result.current.rows?.[1].included_in_planning).toBe(false);
  expect(api.get).toHaveBeenCalledTimes(1);
  const body = vi.mocked(api.patch).mock.calls[0][1] as { tab_id: string };
  expect(body.tab_id).toMatch(/^[a-f0-9]{32}$/);

  event(body.tab_id);
  await waitFor(() => expect(qc.isFetching()).toBe(0));
  expect(api.get).toHaveBeenCalledTimes(1);

  // Событие называет две области с общими списками — список читается один раз.
  event('0'.repeat(32));
  await waitFor(() => expect(qc.isFetching()).toBe(0));
  expect(api.get).toHaveBeenCalledTimes(2);
});

it('после отказа сервера возвращает только отклонённую галочку и сверяет список', async () => {
  const { qc, result, onError } = open();
  vi.mocked(api.patch).mockRejectedValue(new Error('Команда не участвует в проекте'));
  vi.mocked(api.get).mockResolvedValue(rows);
  act(() => result.current.project({ key: 'P-1', team: 'А', included: false }));
  await waitFor(() => expect(onError).toHaveBeenCalled());
  await waitFor(() => expect(qc.isFetching()).toBe(0));
  expect(result.current.rows?.[0].project_included).toBe(true);
  expect(api.get).toHaveBeenCalledTimes(1);
});
