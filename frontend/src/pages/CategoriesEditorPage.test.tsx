// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen } from '@testing-library/react';
import { App } from 'antd';
import { expect, it, vi } from 'vitest';
import CategoriesEditorPage from './CategoriesEditorPage';
import { getIssueChildrenByTab, getTreeRoots } from '../api/issues';

vi.mock('../hooks/useAuth', () => ({ useAuth: () => ({ user: null }) }));
vi.mock('../contexts/HelpContext', () => ({ useRegisterHelp: vi.fn() }));
vi.mock('../hooks/useGlobalTeamFilter', () => ({ useGlobalTeamFilter: () => ({ queryParams: { teams: 'ERP' } }) }));
vi.mock('../hooks/useScope', () => ({ useScopeProjects: () => ({}) }));
vi.mock('../hooks/useSettings', () => ({ useJiraBaseUrl: () => ({}) }));
vi.mock('../hooks/useTeamRegistry', () => ({ useTeamRegistry: () => ({}) }));
vi.mock('../hooks/useCategories', () => ({ useCategories: () => ({ options: [], labels: {} }) }));
vi.mock('../api/issues', () => ({
  getTreeCounts: async () => ({ stack: 0, active: 101, initiatives: 0, archive: 0, archive_target: 0 }),
  locateIssue: async () => ({ found: true, id: 'child', tab: 'active', ancestor_ids: ['root'] }),
  getTreeRoots: vi.fn(async ({ focus_id }) => focus_id
    ? { items: [{ id: 'root', key: 'T-1', has_children: true }], focus_found: true, total: 101, offset: 100, statuses: [] }
    : { items: [], total: 0, offset: 0, statuses: [] }),
  getIssueChildrenByTab: vi.fn(async () => [{ id: 'child', key: 'T-2', summary: 'Искомая задача' }]),
}));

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
