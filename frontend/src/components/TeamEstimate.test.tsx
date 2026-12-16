// @vitest-environment jsdom
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useTeamEstimate } from './TeamEstimate';

const plans = [
  { id: 'empty', name: 'План', status: 'draft', team: 'A', year: 2027, quarter: 'Q1', estimate_count: 0 },
  { id: 'saved', name: 'План', status: 'draft', team: 'A', year: 2027, quarter: 'Q1', estimate_count: 1 },
];
vi.mock('../hooks/usePlanning', () => ({ useScenarios: () => ({ data: plans, isSuccess: true }) }));
vi.mock('../hooks/useGlobalPeriod', () => ({ useGlobalPeriod: () => ({ period: { year: 2027, quarter: 1 } }) }));
vi.mock('../api/client', () => ({
  api: { get: async (_url: string, params: { scenario: string }) =>
    params.scenario === 'saved' ? { P: { analyst: 40, dev: 40, qa: 20 } } : {} },
}));

afterEach(() => {
  cleanup();
  localStorage.removeItem('planning_scenario_id');
});

function open(fixed?: string) {
  const qc = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) =>
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  return renderHook(() => useTeamEstimate('A', true, true, fixed
    ? { year: 2027, quarter: 1, scenario: fixed } : undefined), { wrapper });
}

it('два одинаковых названия — без явного выбора открыт вариант с оценкой', async () => {
  localStorage.setItem('planning_scenario_id', 'previous-quarter');
  const { result } = open();
  await waitFor(() => expect(result.current.estimates?.P?.dev).toBe(40));
  expect(result.current.context).toContain('Вариант 2');
  expect(localStorage.getItem('planning_scenario_id')).toBe('saved');
});

it('бэклог открывает выбранный сценарий, переход на другой не смешивает часы', async () => {
  localStorage.setItem('planning_scenario_id', 'saved');
  const backlog = open();
  await waitFor(() => expect(backlog.result.current.estimates?.P?.dev).toBe(40));
  const scenario = open('empty');
  await waitFor(() => expect(scenario.result.current.estimates).toEqual({}));
  expect(scenario.result.current.context).toContain('Вариант 1');
  const pick = vi.fn();
  render(scenario.result.current.switchDraft(pick));
  fireEvent.click(screen.getByText('Открыть другой черновик с сохранёнными оценками (1)'));
  expect(pick).toHaveBeenCalledWith('saved');
});

it('в бэклоге кнопка «Оценки» не меняет название после заполнения часов', async () => {
  const { result } = open();
  await waitFor(() => expect(result.current.estimates?.P?.dev).toBe(40));
  const project = { title: 'Проект', project_priorities: { A: 1 } };
  render(<>{result.current.button({ ...project, jira_key: 'P' })}{result.current.button({ ...project, jira_key: 'Q' })}</>);
  for (const key of ['P', 'Q']) {
    expect(screen.getByRole('button', { name: 'Оценки ' + key }).textContent).toBe('Оценки');
  }
});

it('переход из пустого черновика в бэклоге сохраняет выбор для сценариев', async () => {
  localStorage.setItem('planning_scenario_id', 'empty');
  const { result } = open();
  await waitFor(() => expect(result.current.estimates).toEqual({}));
  render(result.current.header);
  fireEvent.click(screen.getByText('Открыть другой черновик с сохранёнными оценками (1)'));
  await waitFor(() => expect(result.current.estimates?.P?.dev).toBe(40));
  expect(result.current.context).toContain('Вариант 2 · 1 оценка');
  expect(localStorage.getItem('planning_scenario_id')).toBe('saved');
});
