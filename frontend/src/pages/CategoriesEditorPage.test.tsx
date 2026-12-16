// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { expect, it, vi } from 'vitest';
import CategoriesEditorPage from './CategoriesEditorPage';
import { getIssueChildrenByTab, getTreeRoots, verifyIssue } from '../api/issues';
import type { IssueTreeRootNode } from '../types/api';

vi.mock('../hooks/useAuth', () => ({ useAuth: () => ({ user: null }) }));
vi.mock('../contexts/HelpContext', () => ({ useRegisterHelp: vi.fn() }));
vi.mock('../hooks/useGlobalTeamFilter', () => ({ useGlobalTeamFilter: () => ({ queryParams: { teams: 'ERP' } }) }));
vi.mock('../hooks/useScope', () => ({ useScopeProjects: () => ({}) }));
vi.mock('../hooks/useSettings', () => ({ useJiraBaseUrl: () => ({}) }));
vi.mock('../hooks/useTeamRegistry', () => ({ useTeamRegistry: () => ({}) }));
vi.mock('../hooks/useCategories', () => ({ useCategories: () => ({
  options: [{ value: 'initiatives_rfa', label: 'Проекты' }, { value: 'unfilled_worklog', label: 'Сомнительные' }],
  labels: { initiatives_rfa: 'Проекты', unfilled_worklog: 'Сомнительные' },
}) }));
vi.mock('../api/issues', () => ({
  verifyIssue: vi.fn(async () => ({ ok: true, verified_count: 0 })),
  getTreeCounts: async () => ({ stack: 0, active: 101, initiatives: 0, archive: 0, archive_target: 0 }),
  locateIssue: async () => ({ found: true, id: 'child', tab: 'active', ancestor_ids: ['root'] }),
  getTreeRoots: vi.fn(async ({ focus_id }) => focus_id
    ? { items: [{ id: 'root', key: 'T-1', has_children: true }], focus_found: true, total: 101, offset: 100, statuses: [] }
    : { items: [], total: 0, offset: 0, statuses: [] }),
  getIssueChildrenByTab: vi.fn(async () => [{ id: 'child', key: 'T-2', summary: 'Искомая задача' }]),
}));

it.each([null, 'unfilled_worklog'])('подсказка для инициативы с категорией %s требует сохранения', async assigned => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(verifyIssue).mockClear();
  vi.mocked(getTreeRoots).mockResolvedValueOnce({
    items: [{
      id: 'p', key: 'T-3', summary: 'Проект команды', issue_type: 'Инициатива',
      has_children: true, assigned_category: assigned, category: 'unfilled_worklog',
      recommended_category: 'initiatives_rfa',
    } as IssueTreeRootNode],
    offset: 0, limit: 100, total: 1, statuses: [],
  });
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><App><CategoriesEditorPage /></App></QueryClientProvider>);
  try {
    const hint = await screen.findByText('Рекомендуется · Проекты', {}, { timeout: 3000 });
    expect(screen.getByText(assigned ? 'Сомнительные' : 'Не назначена')).toBeTruthy();
    fireEvent.click(hint);
    expect(verifyIssue).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTitle('Сохранить категорию'));
    fireEvent.click(await screen.findByText('Только эту задачу'));
    await waitFor(() => expect(verifyIssue).toHaveBeenCalledWith('p', false, false, 'initiatives_rfa', true));
  } finally {
    view.unmount();
    vi.unstubAllGlobals();
  }
});

it('показывает одну категорию у проекта, этапа и самостоятельной работы, сохраняя ручные решения', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(verifyIssue).mockClear();
  const task = { issue_type: 'Задача', category: 'initiatives_rfa', assigned_category: null } as IssueTreeRootNode;
  vi.mocked(getTreeRoots).mockResolvedValueOnce({
    items: [
      { ...task, id: 'p', key: 'P', issue_type: 'Инициатива', category: 'initiatives_rfa', has_children: true },
      { ...task, id: 'q', key: 'Q', issue_type: 'Эпик', summary: 'Самостоятельная работа' },
    ],
    offset: 0, limit: 100, total: 2, statuses: [],
  });
  vi.mocked(getIssueChildrenByTab)
    .mockResolvedValueOnce([{ ...task, id: 'stage', key: 'E', parent_key: 'P', issue_type: 'Эпик',
      assigned_category: 'initiatives_rfa', has_children: true }])
    .mockResolvedValueOnce([
      { ...task, id: 'child', key: 'C', parent_key: 'E', has_children: true },
      { ...task, id: 'other', key: 'O', parent_key: 'E', assigned_category: 'unfilled_worklog' },
    ])
    .mockResolvedValueOnce([{ ...task, id: 'sub', key: 'S', parent_key: 'C', assigned_category: 'initiatives_rfa' }]);
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><App><CategoriesEditorPage /></App></QueryClientProvider>);
  const row = async (key: string) => (await screen.findByText(key)).closest('tr')!;
  try {
    for (const key of ['P', 'E', 'C']) {
      fireEvent.click((await row(key)).querySelector('.ant-table-row-expand-icon')!);
    }
    expect((await row('S')).textContent).toContain('Проекты');
    expect((await row('C')).textContent).toContain('Проекты');
    expect((await row('Q')).textContent).toContain('Проекты');
    expect((await row('O')).textContent).toContain('Сомнительные');
    expect(screen.queryByTitle('Сохранить категорию')).toBeNull();
    expect(verifyIssue).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    vi.unstubAllGlobals();
  }
});

it('по ключу открывает другую вкладку, вторую страницу и ветку в выбранной команде', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><App><CategoriesEditorPage /></App></QueryClientProvider>);
  const input = screen.getByPlaceholderText(/Ключ во всех вкладках/);
  fireEvent.change(input, { target: { value: 't-2' } });
  fireEvent.keyDown(input, { key: 'Enter', keyCode: 13 });
  expect(await screen.findByText('Искомая задача', {}, { timeout: 3000 })).toBeTruthy();
  expect(getTreeRoots).toHaveBeenCalledWith(expect.objectContaining({ tab: 'active', focus_id: 'child', teams: 'ERP' }));
  expect(getIssueChildrenByTab).toHaveBeenCalledWith('root', 'active', expect.objectContaining({ teams: 'ERP' }));
  expect(view.container.querySelector('.ant-pagination-item-active')?.textContent).toBe('2');
  view.unmount();
  vi.unstubAllGlobals();
});
