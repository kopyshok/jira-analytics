// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App } from 'antd';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { PlanningPageState } from '../../pages/PlanningPage';
import type { AllocationResponse, ResourceBase, ResourceSummaryOut } from '../../types/api';
import BacklogSections from './BacklogSections';
import PlanningCapacityPanel from './PlanningCapacityPanel';
import { teamGroupFilter } from '../../utils/projectGroups';
import { visibleAllocations } from '../../utils/planning';

vi.mock('../../hooks/useGlobalPeriod', () => ({ useGlobalPeriod: () => ({}) }));
vi.mock('../../hooks/useCapacity', () => ({ useEmployees: () => ({}) }));
vi.mock('../../hooks/useRoles', () => ({ useRoles: () => ({ data: [] }) }));
vi.mock('../../hooks/usePlanning', () => ({ useScenarioAssigneeCandidates: () => ({}) }));
vi.mock('../TeamEstimate', () => ({ useTeamEstimate: () => ({ button: () => null, switchDraft: () => null }) }));
vi.mock('./QuarterResults', () => ({ ResultButton: () => null }));
vi.mock('../../api/uiConfig', () => ({ getHiddenSections: async () => ({ keys: [] }) }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('показывает один общий проект и раздельную нагрузку, выбор групп не снимает галочку проекта', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const project: AllocationResponse = {
    id: 'one', included: true, jira_key: 'P-1', title: 'Пилот', project_priority: true,
    scenario_id: 's', backlog_item_id: 'b', issue_id: 'p', planned_hours: 20, priority: 1,
    estimate_hours: null, estimate_analyst_hours: null, estimate_dev_hours: null,
    estimate_qa_hours: null, estimate_opo_hours: null, opo_analyst_ratio: null,
    override_estimate_analyst_hours: 5, override_estimate_dev_hours: 15,
    override_estimate_qa_hours: 0, override_estimate_opo_hours: 0, has_children_in_backlog: false,
    assignee_employee_id: null, assignee_display_name: null, assignee_role: null,
    developer_employee_id: null, developer_display_name: null, customer: null,
    impact: null, risk: null, cost_type: null, source_category: null, status: null, status_category: null,
    subgroup_ids: ['a', 'b'], subgroup_hours: {
      a: { analyst: 5, dev: 2, qa: 0, opo: 0 }, b: { analyst: 0, dev: 13, qa: 0, opo: 0 },
    },
  };
  const toggleAllocation = vi.fn();
  const filter = teamGroupFilter(['a'], [{ id: 'a', name: 'Первая' }, { id: 'b', name: 'Вторая' }]);
  const selected = visibleAllocations([project], filter);
  const p = {
    isDraft: true, scenarioId: 's', scenario: { team: 'T', year: 2027, quarter: 'Q1' },
    allocations: [project], roles: [], hasSubgroups: true, teamAssigneeOptions: [],
    subgroupOptions: [{ value: 'a', label: 'Первая' }, { value: 'b', label: 'Вторая' }],
    shownSections: [{ id: '__shared__', name: 'Общие проекты', items: selected,
      rows: [{ key: 'one', items: selected, included: true }] }],
    collapsedSections: new Set(), missingStages: new Set(), flashingIds: new Set(),
    quarterResults: {}, rowStateClass: () => '', registerRowRef: vi.fn(), toggleAllocation,
  } as unknown as PlanningPageState;
  const summary = {
    roles: ['analyst', 'dev'], subgroups: [{ id: 'a', name: 'Первая' }, { id: 'b', name: 'Вторая' }],
    available_for_backlog_by_role: { analyst: 20, dev: 30 }, available_for_backlog_total: 50,
    available_by_subgroup_role: { a: { analyst: 20 }, b: { dev: 30 } },
  } as unknown as ResourceSummaryOut;
  const base = { employees: [], role_totals: {} } as unknown as ResourceBase;
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><App>
    <BacklogSections p={p} />
    <PlanningCapacityPanel resourceBase={base} summary={summary} scenarioId="s" quarter="1"
      allocations={[project]} includedCount={1} />
  </App></QueryClientProvider></MemoryRouter>);
  expect(screen.getByText('Пилот')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Открыть P-1 в разборе задач' }).getAttribute('href')).toBe('/categories?q=P-1');
  expect(screen.getByText('Первая · 7 ч, Вторая · 13 ч')).toBeTruthy();
  expect(screen.getByText('из 20 ч проекта')).toBeTruthy();
  expect(screen.getByText('7 / 20 ч')).toBeTruthy();
  expect(screen.getByText('13 / 30 ч')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Группы проекта P-1' }));
  fireEvent.click(await screen.findByRole('checkbox', { name: 'Вторая' }));
  expect(toggleAllocation).not.toHaveBeenCalled();
});
