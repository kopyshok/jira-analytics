// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { StrictMode } from 'react';
import { expect, it, vi } from 'vitest';
import CategoriesEditorPage from './CategoriesEditorPage';
import { getIssueChildrenByTab, getTreeRoots, locateIssue, verifyIssue } from '../api/issues';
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
  locateIssue: vi.fn(async () => ({ found: true, id: 'child', tab: 'active', ancestor_ids: ['root'] })),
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

// Повторный заход — очередь уже в памяти, поиск стартует на первом же проходе.
// StrictMode — как в локальном сервисе: второй проход не должен его отменить.
it.each([
  { state: 'первый заход', warm: false },
  { state: 'повторный заход', warm: true },
])('по ссылке с ключом из сценария сама находит задачу и подсвечивает строку ($state)', async ({ warm }) => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
  const client = new QueryClient();
  const page = <StrictMode><QueryClientProvider client={client}><App><CategoriesEditorPage /></App></QueryClientProvider></StrictMode>;
  if (warm) {
    const first = render(page);
    await screen.findByText('Все задачи разобраны', {}, { timeout: 3000 });
    first.unmount();
  }
  window.history.replaceState({}, '', '/categories?q=T-2');
  const view = render(page);
  try {
    expect(await screen.findByText('Искомая задача', {}, { timeout: 3000 })).toBeTruthy();
    expect(view.container.querySelector('tr.tree-row-search-hit')?.textContent).toContain('T-2');
    expect((screen.getByPlaceholderText(/Ключ во всех вкладках/) as HTMLInputElement).value).toBe('T-2');
    expect(view.container.querySelector('.category-queue-card.is-active')?.textContent).toContain('Активные');
  } finally {
    view.unmount();
    window.history.replaceState({}, '', '/');
    vi.unstubAllGlobals();
  }
});

it.each([
  { place: 'на открытой вкладке', tab: 'archive', nested: false, initial: true },
  { place: 'на другой странице', tab: 'initiatives', nested: false, initial: false },
  { place: 'внутри закрытой ветки', tab: 'initiatives', nested: true, initial: false },
  { place: 'на вкладке дочерних задач', tab: 'stack', nested: false, initial: false },
] as const)('находит контекст $place и подсвечивает без права редактирования', async ({ tab, nested, initial }) => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
  const context = {
    id: 'ctx', key: 'T-12', issue_type: nested ? 'Эпик' : 'Инициатива',
    is_context: true, has_children: true, include_in_analysis: true,
  } as IssueTreeRootNode;
  const root = nested ? { ...context, id: 'parent', key: 'T-11', issue_type: 'Инициатива' } : context;
  vi.mocked(locateIssue).mockResolvedValueOnce({ found: true, id: 'ctx', tab, ancestor_ids: nested ? ['parent'] : [] });
  vi.mocked(getTreeRoots).mockImplementation(async params => {
    const visible = initial ? params.tab === 'stack' : params.tab === 'initiatives' && !!params.focus_id;
    return {
      items: visible ? [root] : [], focus_found: visible, statuses: [],
      total: initial ? 1 : 101, offset: initial ? 0 : 100, limit: 100,
    };
  });
  if (nested) vi.mocked(getIssueChildrenByTab).mockResolvedValueOnce([context]);
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><App><CategoriesEditorPage /></App></QueryClientProvider>);
  try {
    if (initial) await screen.findByText('T-12');
    const input = screen.getByPlaceholderText(/Ключ во всех вкладках/);
    fireEvent.change(input, { target: { value: ' t-12 ' } });
    fireEvent.keyDown(input, { key: 'Enter', keyCode: 13 });
    const hit = () => view.container.querySelector('tr.tree-row-context.tree-row-search-hit');
    await waitFor(() => expect(hit()?.textContent ?? '').toContain('T-12'), { timeout: 3000 });
    expect(hit()?.textContent).toContain('контекст');
    expect(hit()?.querySelector('input[type="checkbox"]:disabled')).toBeTruthy();
    expect(view.container.querySelector('.category-queue-card.is-active')?.textContent)
      .toContain(initial ? 'К разбору' : 'Проекты');
    fireEvent.change(input, { target: { value: '' } });
    expect(hit()).toBeNull();
  } finally {
    view.unmount();
    vi.mocked(getTreeRoots).mockRestore();
    vi.unstubAllGlobals();
  }
});

it('не открывает отфильтрованную задачу по совпадению только родителя', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(getIssueChildrenByTab).mockResolvedValue([]);
  const client = new QueryClient();
  const view = render(<QueryClientProvider client={client}><App><CategoriesEditorPage /></App></QueryClientProvider>);
  try {
    const input = screen.getByPlaceholderText(/Ключ во всех вкладках/);
    fireEvent.change(input, { target: { value: 'T-2' } });
    fireEvent.keyDown(input, { key: 'Enter', keyCode: 13 });
    expect(await screen.findByText(/недоступна при текущих фильтрах/)).toBeTruthy();
    expect(view.container.querySelector('.tree-row-search-hit')).toBeNull();
    expect(view.container.querySelector('.category-queue-card.is-active')?.textContent).toContain('К разбору');
  } finally {
    view.unmount();
    vi.mocked(getIssueChildrenByTab).mockRestore();
    vi.unstubAllGlobals();
  }
});
