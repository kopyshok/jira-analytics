// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { App } from 'antd';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { groupStages } from '../components/PreviewProjects';
import type { BacklogItemResponse } from '../types/api';
import { projectGroupIds, visibleGroupHours } from '../utils/projectGroups';
import BacklogPage from './BacklogPage';

vi.mock('../hooks/useAuth', () => ({ useAuth: () => ({ user: null }) }));
vi.mock('../contexts/HelpContext', () => ({ useRegisterHelp: vi.fn() }));
vi.mock('../hooks/useGlobalTeamFilter', () => ({
  useGlobalTeamFilter: () => ({ selectedTeams, queryParams: { teams: selectedTeams.join(','), subgroups: 'one' } }),
}));
vi.mock('../hooks/useGlobalPeriod', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useGlobalPeriod')>(),
  useGlobalPeriod: () => ({ period: { year: 2027, quarter: 1 } }),
}));
vi.mock('../api/client', () => ({ api: { get: vi.fn(), put: vi.fn() }, BASE_URL: '' }));

const hours = { analyst: 0, dev: 10, qa: 0, opo: 0 };
let selectedTeams: string[];
let allocated: boolean;
const split = { one: hours, two: { ...hours, dev: 20 } };
const project = {
  id: 'p', jira_key: 'P-2', issue_id: 'p', title: 'Общий проект', team: 'А',
  project_priorities: { А: 1 }, subgroup_ids: ['one', 'two'], subgroup_hours: split,
  estimate_dev_hours: 30, estimate_hours: 30, approved_scenarios: [],
  children: [{ id: 's', issue_id: 's', key: 'S-1', title: 'Этап', team: 'А', estimate_hours: 50 }],
};

beforeEach(() => {
  selectedTeams = ['А'];
  allocated = true;
  vi.clearAllMocks();
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.get).mockImplementation(async path => {
    if (path === '/teams/registry') return [{ name: 'А', has_subgroups: true, subgroups: [
      { id: 'one', name: 'Первая' }, { id: 'two', name: 'Вторая' },
    ] }];
    if (path === '/backlog') return [
      project, { ...project, id: 'p1', issue_id: 'p1', jira_key: 'P-1', title: 'Одиночный проект',
        subgroup_ids: ['one'], subgroup_hours: null, children: [] },
    ];
    if (path === '/backlog/stages') return { items: [], missing: [{ key: 'P-1', title: 'Одиночный проект', subgroup_ids: ['one'] }] };
    if (path === '/backlog/team-estimates') return { 'P-2': { version: 'v', ...hours, dev: 30, subgroup_hours: allocated ? split : null } };
    if (path === '/backlog/project-quarters/P-2') return { periods: [], drafts: [], stages: [] };
    return [];
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function open(view = 'active') {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/backlog?view=' + view]}>
    <App><BacklogPage /></App>
  </MemoryRouter></QueryClientProvider>);
}

it.each(['active', 'quarterly', 'archived'])('показывает один общий проект и сворачивает секцию на вкладке %s', async view => {
  open(view);
  const section = (await screen.findByText(/Общие проекты ·/)).closest('button')!;
  expect(screen.getAllByText('P-2')).toHaveLength(1);
  await waitFor(() => expect(screen.getByText('P-2').closest('tr')?.textContent).toContain('Первая · 10 ч, Вторая · 20 ч'));
  if (view !== 'archived') await waitFor(() => expect(section.textContent).toContain('10 ч'));
  expect(section.textContent).not.toContain('50 ч');
  fireEvent.click(section);
  expect(screen.queryByText('P-2')).toBeNull();
  expect(screen.getByText('P-1')).toBeTruthy();
  if (view !== 'active') expect(screen.queryByLabelText('Группы проекта P-1')).toBeNull();
  expect(api.get).toHaveBeenCalledWith('/backlog/stages', { team: 'А', subgroups: 'one', year: '2027', quarter: '1' });
});

it('добавляет группу без назначения остальных и передаёт исходный состав', async () => {
  open();
  fireEvent.click(await screen.findByLabelText('Группы проекта P-1'));
  const dialog = within(await screen.findByRole('dialog'));
  expect((dialog.getByRole('checkbox', { name: 'Первая' }) as HTMLInputElement).checked).toBe(true);
  fireEvent.click(dialog.getByRole('checkbox', { name: 'Вторая' }));
  fireEvent.click(dialog.getByText('Сохранить'));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith('/backlog/project-groups/P-1', {
    team: 'А', year: 2027, quarter: 1, subgroup_ids: ['one', 'two'], previous: ['one'],
  }));
});

async function openEstimate() {
  open();
  const button = await screen.findByLabelText('Оценки P-2');
  // Запрос оценок начинается только после получения списка сценариев.
  await waitFor(() => expect(button.hasAttribute('disabled')).toBe(false), { timeout: 5000 });
  if (!allocated) expect(screen.getByText('Общая оценка без разбивки')).toBeTruthy();
  fireEvent.click(button);
  return within(await screen.findByRole('dialog'));
}

it('сохраняет оценки обеих групп и итог проекта даже при фильтре одной группы', async () => {
  const dialog = await openEstimate();
  fireEvent.change(dialog.getByLabelText('Первая ПР'), { target: { value: '12' } });
  expect(dialog.getByText('Итого по проекту 32 ч')).toBeTruthy();
  fireEvent.click(dialog.getByText('Сохранить оценку'));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith('/backlog/team-estimates/P-2', {
    team: 'А', year: 2027, quarter: 1, version: 'v', subgroup_ids: ['one', 'two'],
    subgroup_hours: { one: { ...hours, dev: 12 }, two: split.two }, hours: { ...hours, dev: 32 },
  }));
});

it('не разносит прежнюю оценку по группам автоматически и требует заполнить каждую долю', async () => {
  allocated = false;
  const dialog = await openEstimate();
  expect(dialog.getByText('Общая оценка без разбивки · 30 ч')).toBeTruthy();
  const save = dialog.getByText('Сохранить оценку').closest('button')!;
  fireEvent.change(dialog.getByLabelText('Первая ПР'), { target: { value: '30' } });
  expect(save.disabled).toBe(true);
  fireEvent.change(dialog.getByLabelText('Вторая ПР'), { target: { value: '0' } });
  expect(save.disabled).toBe(false);
  expect(dialog.getByText('Исходная оценка проекта · 30 ч')).toBeTruthy();
  expect(api.put).not.toHaveBeenCalled();
});

it('не применяет доли и редактор одной команды к сводному списку нескольких команд', async () => {
  selectedTeams = ['А', 'Б'];
  open();
  await waitFor(() => expect(screen.getByText('P-2').closest('tr')?.textContent).toContain('Первая · 10 ч, Вторая · 20 ч'));
  expect(screen.queryByText(/Общие проекты ·/)).toBeNull();
  expect(screen.queryByLabelText('Группы проекта P-2')).toBeNull();
});

it('у отдельно утверждённых этапов без индекса сохраняет их собственные группы и часы', () => {
  const stages = ['one', 'two', 'one'].map((subgroup_id, index) => ({
    id: 's' + index, jira_key: 'S-' + index, team: 'А', subgroup_id, estimate_hours: 5,
    parent_context: { key: 'P', title: 'Прежний проект', subgroup_ids: ['other'], project_priorities: { А: 1 } },
  })) as unknown as BacklogItemResponse[];
  const result = groupStages(stages, new Map(), true)!;
  expect(result).toHaveLength(1);
  expect(result[0].estimate_hours).toBe(15);
  expect(projectGroupIds(result[0])).toEqual(['one', 'two']);
  expect(projectGroupIds({ subgroup_ids: [], subgroup_id: 'other' })).toEqual([]);
  expect(visibleGroupHours(project as unknown as BacklogItemResponse, ['one', 'two']).estimate_hours).toBe(30);
});
