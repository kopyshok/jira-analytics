// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App } from 'antd';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { PlanningPageState } from '../../pages/PlanningPage';
import type { QuarterResult } from '../../types/api';
import { ResultButton, ScenarioResults } from './QuarterResults';

vi.mock('../../api/client', () => ({ api: { get: vi.fn(), put: vi.fn() }, BASE_URL: '' }));

const stage = (id: string, kind: 'discovery' | 'delivery', extra = {}) => ({
  id, key: id.toUpperCase(), title: `Этап ${id}`, status: 'Backlog', closed: null, done: false, kind, hours: null, due: null, ...extra,
});
const result = (key: string, extra: Partial<QuarterResult> = {}): QuarterResult => ({
  key, title: `Проект ${key}`, team: 'A', mode: 'work', goal: '', ids: [], version: `v-${key}`, end: '2027-03-31',
  status: 'work', total: 0, done: 0, options: [], ...extra,
});
const rows = {
  a1: result('P-1', { options: [stage('d1', 'discovery', { hours: 40, due: '2027-04-15' }), stage('e1', 'delivery')] }),
  a2: result('P-2', { untyped: 2 }),
  a3: result('P-3', { mode: 'deliver', status: 'pending', ids: ['e3'], total: 1, options: [stage('e3', 'delivery'), stage('d3', 'discovery')] }),
};

function page(extra: Partial<PlanningPageState> = {}) {
  const p = { quarterResults: { data: rows, error: null }, isDraft: true, scenario: { team: 'A' }, scenarioId: 's',
    approval: null, setApproval: vi.fn(), ...extra } as unknown as PlanningPageState;
  render(<QueryClientProvider client={new QueryClient()}><App><ScenarioResults p={p} /></App></QueryClientProvider>);
  return p;
}
const project = (key: string) => within(screen.getByText(new RegExp(`^${key} ·`)).parentElement!.parentElement!);

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.get).mockImplementation(async path => path === '/ui-config/jira-base-url' ? { base_url: 'https://jira.invalid' } : {});
  vi.mocked(api.put).mockResolvedValue({ ok: true });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it('общее окно отмечает сдачу по нескольким проектам и сохраняет только изменённые', async () => {
  page();
  fireEvent.click(screen.getByRole('button', { name: 'Отметить сдачу' }));
  const save = (await screen.findByText('Сохранить')).closest('button')!;
  expect(save.disabled).toBe(true);
  // Discovery предлагается наравне с Delivery, с оценкой и сроком.
  fireEvent.click(project('P-1').getByText('Сдать в квартале'));
  expect(project('P-1').getByText('Discovery')).toBeTruthy();
  expect(project('P-1').getByText(/оценка 40 ч/)).toBeTruthy();
  expect(project('P-1').getByText(/срок 15\.04\.2027 — позже конца квартала/)).toBeTruthy();
  expect(save.disabled).toBe(true);
  fireEvent.click(project('P-1').getByText('D1'));
  expect(save.disabled).toBe(false);
  expect(screen.getByText('К сдаче 2')).toBeTruthy();
  // У проекта без типизированных этапов окно объясняет, почему выбрать нечего.
  fireEvent.click(project('P-2').getByText('Сдать в квартале'));
  expect(project('P-2').getByText(/2 эпика без типа этапа/)).toBeTruthy();
  expect(save.disabled).toBe(true);
  fireEvent.click(project('P-2').getByText('Только работы'));
  fireEvent.click(project('P-3').getByText('D3'));
  fireEvent.click(save);
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
  expect(api.put).toHaveBeenCalledWith('/planning/scenarios/s/results/a1',
    { team: 'A', approved: false, version: 'v-P-1', mode: 'deliver', goal: '', ids: ['d1'] });
  expect(api.put).toHaveBeenCalledWith('/planning/scenarios/s/results/a3',
    { team: 'A', approved: false, version: 'v-P-3', mode: 'deliver', goal: '', ids: ['e3', 'd3'] });
});

it('при утверждении сохраняет правки и утверждает со свежими версиями', async () => {
  const submit = vi.fn();
  const p = page({ approval: { note: 'Про группы', submit } });
  vi.mocked(api.get).mockImplementation(async path => path === '/planning/scenarios/s/results'
    ? { ...rows, a1: { ...rows.a1, version: 'new' } } : { base_url: null });
  expect(await screen.findByText('Про группы')).toBeTruthy();
  fireEvent.click(project('P-1').getByText('Сдать в квартале'));
  fireEvent.click(project('P-1').getByText('E1'));
  fireEvent.click(screen.getByText('Утвердить').closest('button')!);
  await waitFor(() => expect(submit).toHaveBeenCalledWith({ a1: 'new', a2: 'v-P-2', a3: 'v-P-3' }));
  expect(api.put).toHaveBeenCalledTimes(1);
  expect(p.setApproval).toHaveBeenCalledWith(null);
});

it('без правок утверждает с текущими версиями', async () => {
  const submit = vi.fn();
  page({ approval: { note: '', submit } });
  fireEvent.click((await screen.findByText('Утвердить')).closest('button')!);
  await waitFor(() => expect(submit).toHaveBeenCalledWith({ a1: 'v-P-1', a2: 'v-P-2', a3: 'v-P-3' }));
  expect(api.put).not.toHaveBeenCalled();
});

it('после утверждения сдачу можно назначить и дополнить, но не снять', async () => {
  page({ isDraft: false });
  fireEvent.click(screen.getByRole('button', { name: 'По проектам' }));
  await screen.findByText('Сохранить');
  // Принятая сдача: переключателя нет, прежний этап заблокирован, новый можно добавить.
  expect(project('P-3').queryByText('Только работы')).toBeNull();
  const [kept, added] = project('P-3').getAllByRole('checkbox') as HTMLInputElement[];
  expect([kept.disabled, added.disabled]).toEqual([true, false]);
  fireEvent.click(project('P-1').getByText('Сдать в квартале'));
  fireEvent.click(project('P-1').getByText('E1'));
  fireEvent.click(screen.getByText('Сохранить').closest('button')!);
  await waitFor(() => expect(api.put).toHaveBeenCalledExactlyOnceWith('/planning/scenarios/s/results/a1',
    { team: 'A', approved: true, version: 'v-P-1', mode: 'deliver', goal: '', ids: ['e1'] }));
});

it('окно проекта в утверждённом сценарии назначает сдачу и показывает пометку', async () => {
  render(<QueryClientProvider client={new QueryClient()}><App>
    <ResultButton scenarioId="s" allocId="a1" team="A" draft={false} row={{ ...rows.a1, late: '2026-12-28' }} />
  </App></QueryClientProvider>);
  fireEvent.click(screen.getByRole('button', { name: 'Итог · Только работы' }));
  expect(await screen.findByText('Сдача назначена после утверждения плана · 28.12.2026')).toBeTruthy();
  const ok = screen.getByText('Назначить сдачу').closest('button')!;
  expect(ok.disabled).toBe(true);
  fireEvent.click(screen.getByText('Сдать в квартале'));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Отчёт сверки готов' } });
  expect(ok.disabled).toBe(false);
  await waitFor(() => expect(screen.getByLabelText('Открыть E1 в Jira').getAttribute('href')).toBe('https://jira.invalid/browse/E1'));
});
