// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import PlanningPage from './PlanningPage';

let skin: 'pult' | null = null;
let resultsOn = false;
let status = 'draft';

vi.mock('../contexts/ThemeContext', async importOriginal => ({
  ...await importOriginal<typeof import('../contexts/ThemeContext')>(),
  useSkin: () => skin,
}));
vi.mock('../hooks/useAuth', () => ({ useAuth: () => ({ user: null }) }));
vi.mock('../contexts/HelpContext', () => ({ useRegisterHelp: vi.fn() }));
vi.mock('../hooks/useGlobalTeamFilter', () => ({
  useGlobalTeamFilter: () => ({ selectedTeams: ['A'], selectedSubgroups: [], queryParams: { teams: 'A' } }),
}));
vi.mock('../hooks/useGlobalPeriod', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useGlobalPeriod')>(),
  useGlobalPeriod: () => ({ period: { year: 2027, quarter: 1 }, setPeriod: vi.fn() }),
}));
// Сводки ресурса к показу результатов не относятся и требуют полного ответа сервера.
vi.mock('../components/planning/ScenarioResourceSummary', () => ({ default: () => null }));
vi.mock('../components/planning/PlanningCapacityPanel', () => ({ default: () => null }));
vi.mock('../api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() }, BASE_URL: '',
}));

const scenario = () => ({ id: 's', name: 'План', team: 'A', year: 2027, quarter: 'Q1', status, external_qa_hours: 0 });
const project = {
  id: 'one', included: true, jira_key: 'P-1', title: 'Пилот', project_priority: true,
  scenario_id: 's', backlog_item_id: 'b', issue_id: 'p', planned_hours: 20, priority: 1,
  estimate_hours: null, estimate_analyst_hours: null, estimate_dev_hours: null,
  estimate_qa_hours: null, estimate_opo_hours: null, opo_analyst_ratio: null,
  override_estimate_analyst_hours: 5, override_estimate_dev_hours: 15,
  override_estimate_qa_hours: 0, override_estimate_opo_hours: 0, has_children_in_backlog: false,
  assignee_employee_id: null, assignee_display_name: null, assignee_role: null,
  developer_employee_id: null, developer_display_name: null, customer: null,
  impact: null, risk: null, cost_type: null, source_category: null, status: null, status_category: null,
};
const results = {
  one: { key: 'P-1', title: 'Пилот', team: 'A', mode: 'work', goal: '', ids: [], version: 'v1', end: '2027-03-31',
    status: 'work', total: 0, done: 0, options: [] },
};
const resultCalls = () => vi.mocked(api.get).mock.calls.filter(([path]) => path.endsWith('/results'));

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.get).mockImplementation(async path => {
    if (path === '/ui-config/quarter-results') return { enabled: resultsOn };
    if (path === '/planning/scenarios') return [scenario()];
    if (path === '/planning/scenarios/s') return scenario();
    if (path === '/planning/scenarios/s/allocations') return [project];
    if (path === '/planning/scenarios/s/results') return results;
    if (path === '/ui-config/hidden-sections') return { keys: [] };
    if (path === '/ui-config/jira-base-url') return { base_url: null };
    if (path === '/backlog/stages') return { items: [], missing: [] };
    if (path === '/planning/scenarios/s/resource') return { employees: [], role_totals: {} };
    if (path === '/planning/scenarios/s/resource-summary') return {
      roles: [], subgroups: [], available_for_backlog_by_role: {}, available_for_backlog_total: 0,
    };
    return [];
  });
  vi.mocked(api.post).mockImplementation(async () => ({ ...scenario(), status: 'approved' }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const open = async () => {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/planning?scenario=s']}>
    <App><PlanningPage /></App>
  </MemoryRouter></QueryClientProvider>);
  await screen.findByText('Пилот');
};
const approveButton = () => screen.getAllByRole('button', { name: /Утвердить/ })[0];

describe.each([['обычная раскладка', null], ['«Пульт»', 'pult']] as const)('%s', (_name, value) => {
  beforeEach(() => { skin = value; });

  it('показ выключен: результаты не запрашиваются, сценарий утверждается сразу', async () => {
    resultsOn = false;
    status = 'draft';
    await open();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith('/ui-config/quarter-results'));
    fireEvent.click(approveButton());
    await waitFor(() => expect(api.post).toHaveBeenCalledWith('/planning/scenarios/s/approve', { result_versions: {} }));
    expect(resultCalls()).toEqual([]);
    expect(screen.queryByText('Результаты квартала')).toBeNull();
    expect(screen.queryByRole('button', { name: /Результат|Итог/ })).toBeNull();
    expect(screen.queryByText('Утвердить результаты квартала?')).toBeNull();
  });

  it('показ выключен: в утверждённом сценарии итогов нет', async () => {
    resultsOn = false;
    status = 'approved';
    await open();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith('/ui-config/quarter-results'));
    await screen.findAllByText(/В черновик|Вернуть в черновик/);
    expect(resultCalls()).toEqual([]);
    expect(screen.queryByText('Результаты квартала')).toBeNull();
    expect(screen.queryByRole('button', { name: /Результат|Итог/ })).toBeNull();
  });

  it('показ включён: полоса, кнопка в строке и окно сдачи при утверждении на месте', async () => {
    resultsOn = true;
    status = 'draft';
    await open();
    expect(await screen.findByText('Результаты квартала')).toBeTruthy();
    expect(await screen.findByRole('button', { name: 'Результат' })).toBeTruthy();
    expect(resultCalls()).toHaveLength(1);
    fireEvent.click(approveButton());
    expect(await screen.findByText('Утвердить результаты квартала?')).toBeTruthy();
    expect(api.post).not.toHaveBeenCalled();
  });
});
