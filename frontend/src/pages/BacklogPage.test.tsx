// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import BacklogPage from './BacklogPage';

vi.mock('../hooks/useAuth', () => ({ useAuth: () => ({ user: null }) }));
vi.mock('../contexts/HelpContext', () => ({ useRegisterHelp: vi.fn() }));
vi.mock('../hooks/useGlobalTeamFilter', () => ({
  useGlobalTeamFilter: () => ({ selectedTeams: ['А'], queryParams: { teams: 'А' } }),
}));
vi.mock('../hooks/useGlobalPeriod', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useGlobalPeriod')>(),
  useGlobalPeriod: () => ({ period: { year: 2027, quarter: 1 } }),
}));
vi.mock('../api/client', () => ({ api: { get: vi.fn(), patch: vi.fn(), put: vi.fn() }, BASE_URL: '' }));

const people = { assignee_display_name: 'Первый', developer_display_name: 'Второй', customer: 'Заказчик этапа' };
const project = {
  id: 'foreign', jira_key: 'P-2', issue_id: 'p2', title: 'Альфа', team: 'Б', is_multi_team: true,
  priority: 8, project_priorities: { А: 8 }, project_included: true, included_in_planning: false,
  in_plan_role: 'by_epics_locked', has_children_in_backlog: true, ...people,
  children: [{ id: 'stage', issue_id: 's1', key: 'S-1', title: 'Этап', team: 'А', ...people,
    priority: 8, included_in_planning: false, in_plan_role: 'regular' }],
};
const excluded = {
  id: 'other', jira_key: 'P-1', issue_id: 'p1', title: 'Бета', team: 'А',
  priority: 1, project_priorities: { А: 1 }, project_included: false, included_in_planning: true,
};
const issue = {
  id: 'plain', jira_key: 'I-1', issue_id: 'i1', title: 'Отдельная задача', team: 'А', included_in_planning: false,
};
const approved = {
  id: 'delivery', jira_key: 'D-1', issue_id: 'd1', title: 'Внедрение', team: 'А', ...people,
  approved_scenarios: [{ id: 'one', name: 'Утверждённый квартальный план группы разработки' }],
  parent_context: { key: 'P-2', title: 'Альфа', project_priorities: { А: 8 }, ...people },
};

// Показ результатов квартала включает администратор; по умолчанию он выключен.
let resultsOn = true;
const open = () => render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/backlog?view=active']}>
  <App><BacklogPage /></App>
</MemoryRouter></QueryClientProvider>);

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.get).mockImplementation(async (path, params) => {
    if (path === '/employees') return [{ id: '1', display_name: 'Ирина', is_active: true }];
    if (path === '/ui-config/quarter-results') return { enabled: resultsOn };
    if (path === '/planning/scenarios') return [
      { id: 'one', name: 'План', team: 'А', year: 2027, quarter: 'Q1', status: 'approved' },
    ];
    if (path === '/backlog/project-quarters/P-2') return { key: 'P-2', periods: [], drafts: [], stages: [] };
    if (path === '/backlog' && params?.view === 'quarterly') return [approved, {
      ...excluded, id: 'whole', estimate_hours: 100, approved_scenarios: approved.approved_scenarios,
      current_people: { ...people, people_source_key: 'S-2' },
      children: [{ ...project.children[0], key: 'S-2', id: 'context', stage_kind: 'delivery' }],
    }];
    if (path === '/planning/scenarios/one/results') return {
      allocation: {
        key: 'P-2', title: 'Альфа', team: 'А', mode: 'deliver', goal: 'Внедрить', ids: [],
        status: 'unconfirmed', end: '2027-03-31', version: 'v1', done: 0, total: 0,
        options: [{ id: 's1', key: 'S-1', title: 'Этап', status: 'В работе' }],
      },
      other: { key: 'P-1', team: 'А', mode: 'work', status: 'work', ids: [], options: [] },
    };
    if (path === '/backlog') return params?.view === 'active' ? [project, excluded, issue] : [];
    if (path === '/backlog/stages') return { items: [], missing: [{ key: 'P-1', title: 'Бета' }] };
    if (path === '/backlog/foreign') return { ...project, duration_dev_days: 4 };
    if (path === '/backlog/other') return { ...excluded, duration_analyst_days: 5, parallel_count_dev: 2 };
    if (path === '/backlog/stage') return project.children[0];
    if (path.endsWith('/hours-breakdown')) return null;
    return [];
  });
  open();
});
afterEach(() => {
  resultsOn = true;
  cleanup();
  vi.unstubAllGlobals();
});

it('в утверждённом сценарии «Оценки» открывают историю проекта без редактирования', async () => {
  const button = await screen.findByRole('button', { name: 'Оценки P-2' });
  expect(button.textContent).toBe('Оценки');
  await waitFor(() => expect(button.hasAttribute('disabled')).toBe(false));
  fireEvent.click(button);
  const dialog = await screen.findByRole('dialog');
  expect(dialog.textContent).toContain('Часы по кварталам · P-2');
  expect(dialog.querySelector('input')).toBeNull();
  expect(screen.queryByText('Сохранить оценку')).toBeNull();
});

it('из бэклога привязывает этап к утверждённой сдаче своей команды без смены оценки', async () => {
  const link = await screen.findByText('Связать этап');
  expect(link.closest('tr')?.dataset.rowKey).toBe('foreign');
  fireEvent.click(link);
  const dialog = (await screen.findByText('Результат квартала')).closest('[role=dialog]')!;
  expect(dialog.textContent).toContain('Внедрить');
  expect(dialog.querySelector('textarea')).toBeNull();
  fireEvent.click(dialog.querySelector('input[type="checkbox"]')!);
  fireEvent.click(dialog.querySelector('button.ant-btn-primary')!);
  await waitFor(() => expect(api.put).toHaveBeenCalledWith('/planning/scenarios/one/results/allocation', {
    approved: true, team: 'А', version: 'v1', mode: 'deliver', goal: 'Внедрить', ids: ['s1'],
  }));
  expect(api.patch).not.toHaveBeenCalled();
});

it('при выключенном показе результатов связи этапов не запрашиваются и кнопки нет', async () => {
  cleanup();
  vi.mocked(api.get).mockClear();
  resultsOn = false;
  open();
  await screen.findAllByText('P-2', undefined, { timeout: 5000 });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith('/ui-config/quarter-results'));
  await waitFor(() => expect(vi.mocked(api.get).mock.calls.some(([path, params]) =>
    path === '/backlog' && params?.view === 'quarterly')).toBe(true));
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(vi.mocked(api.get).mock.calls.filter(([path]) => path.endsWith('/results'))).toEqual([]);
  expect(screen.queryByText('Связать этап')).toBeNull();
});

it('сохраняет порядок выдачи, исключает проект только у команды и не предлагает отдельный этап', async () => {
  await screen.findByText('P-2');
  expect([...document.querySelectorAll('tr.backlog-project')].map(r => r.getAttribute('data-row-key')))
    .toEqual(['foreign', 'other']);
  expect(screen.queryByText('Проект Jira')).toBeNull();
  expect(document.querySelector('.anticon-disconnect')).toBeNull();
  expect(screen.queryByLabelText('В план: S-1')).toBeNull();
  const toggle = screen.getByLabelText('В план: P-2');
  expect(toggle.getAttribute('aria-checked')).toBe('true');
  fireEvent.click(toggle);
  expect(api.patch).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByText('Исключить'));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/projects/P-2/included',
    { team: 'А', included: false, tab_id: expect.stringMatching(/^[a-f0-9]{32}$/) }));
  const inPlan = screen.getByRole('checkbox', { name: 'В плане · 1' });
  fireEvent.click(inPlan);
  expect(screen.getByText('P-2')).toBeTruthy();
  expect(screen.getByText('S-1')).toBeTruthy();
  expect(screen.queryByText('P-1')).toBeNull();
  fireEvent.click(inPlan);
  const restore = screen.getByLabelText('В план: P-1');
  expect(restore.getAttribute('aria-checked')).toBe('false');
  await waitFor(() => expect(restore.hasAttribute('disabled')).toBe(false));
  fireEvent.click(restore);
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/projects/P-1/included',
    { team: 'А', included: true, tab_id: expect.stringMatching(/^[a-f0-9]{32}$/) }));
});

it('показывает выбранные отборы и не возвращает исключённые проекты по отбору без этапов', async () => {
  const missing = await screen.findByRole('checkbox', { name: 'Без этапов · 1' });
  fireEvent.keyDown(missing, { key: 'Enter' });
  expect(missing.getAttribute('aria-checked')).toBe('true');
  expect(missing.querySelector('.anticon-check')).toBeTruthy();
  expect(screen.getByText('P-1')).toBeTruthy();
  fireEvent.click(screen.getByRole('checkbox', { name: 'В плане · 1' }));
  expect(screen.queryByText('P-1')).toBeNull();
  expect(screen.queryByText('P-2')).toBeNull();
  fireEvent.click(missing);
  expect(missing.querySelector('.anticon-check')).toBeNull();
  expect(screen.getByText('P-2')).toBeTruthy();
});

it('выбор заказчика проекта без этапов из сотрудников или заказчиков команды и очистка поля', async () => {
  const customer = await screen.findByLabelText('Заказчик P-1');
  expect(customer.getAttribute('role')).toBe('combobox');
  fireEvent.mouseDown(customer);
  expect(await screen.findByText('Заказчик этапа', { selector: '.ant-select-item-option-content' })).toBeTruthy();
  fireEvent.click(await screen.findByTitle('Ирина'));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/projects/P-1/people',
    { team: 'А', year: 2027, quarter: 1, field: 'customer', value: 'Ирина', previous: null }));
  const assigned = screen.getByLabelText('Заказчик P-2');
  fireEvent.mouseDown(assigned.closest('.ant-select')!.querySelector('.ant-select-clear')!);
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/projects/P-2/people',
    { team: 'А', year: 2027, quarter: 1, field: 'customer', value: null, previous: 'Заказчик этапа' }));
});

it('заказчик обычной задачи Jira меняется в бэклоге, отмена поиска ничего не записывает', async () => {
  const customer = await screen.findByLabelText('Заказчик I-1');
  fireEvent.change(customer, { target: { value: 'Случайный ввод' } });
  fireEvent.keyDown(customer, { key: 'Escape', keyCode: 27 });
  expect(api.patch).not.toHaveBeenCalled();
  fireEvent.change(customer, { target: { value: 'Ирин' } });
  fireEvent.keyDown(customer, { key: 'Enter', keyCode: 13 });
  await waitFor(() => expect(api.patch).toHaveBeenCalledExactlyOnceWith('/backlog/plain', { customer: 'Ирина' }));
});

it('приоритет вводится на проекте своей команды, у этапа поля нет', async () => {
  await screen.findByText('S-1');
  expect(api.get).toHaveBeenCalledWith('/backlog',
    expect.objectContaining({ view: 'active', teams: 'А', year: '2027', quarter: '1' }));
  expect(screen.queryByLabelText('Приоритет S-1')).toBeNull();
  expect(screen.getByText('Без этапов').className).toContain('backlog-missing');
  expect(screen.getByLabelText('Приоритет P-1')).toBeTruthy();
  const input = screen.getByLabelText('Приоритет P-2');
  fireEvent.change(input, { target: { value: '2' } });
  fireEvent.blur(input);
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/projects/P-2/priority',
    { team: 'А', year: 2027, quarter: 1, priority: 2, previous: 8 }));
});

it('приоритет сохраняется по Enter', async () => {
  const input = await screen.findByLabelText('Приоритет P-2');
  input.focus();
  fireEvent.change(input, { target: { value: '3' } });
  fireEvent.keyDown(input, { key: 'Enter', keyCode: 13, which: 13 });
  await waitFor(() => expect(api.patch).toHaveBeenCalledExactlyOnceWith('/backlog/projects/P-2/priority',
    { team: 'А', year: 2027, quarter: 1, priority: 3, previous: 8 }));
});

it('не отправляет приоритет за пределами шкалы', async () => {
  const input = await screen.findByLabelText('Приоритет P-2');
  fireEvent.change(input, { target: { value: '11' } });
  fireEvent.blur(input);
  expect(await screen.findByText('Укажите приоритет от 1 до 10 или очистите поле')).toBeTruthy();
  expect(api.patch).not.toHaveBeenCalled();
});

it('участники редактируются у проекта своей команды с этапом и без него', async () => {
  await screen.findByText('P-2');
  for (const key of ['P-1', 'P-2']) {
    expect(screen.getByLabelText('Аналитик ' + key)).toBeTruthy();
    expect(screen.getByLabelText('Разработчик ' + key)).toBeTruthy();
    const customer = screen.getByLabelText('Заказчик ' + key);
    fireEvent.change(customer, { target: { value: ' Проект ' } });
    fireEvent.keyDown(customer, { key: 'Enter', keyCode: 13 });
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/projects/' + key + '/people',
      { team: 'А', year: 2027, quarter: 1, field: 'customer', value: 'Проект', previous: key === 'P-2' ? 'Заказчик этапа' : null }));
  }
  const customer = screen.getByLabelText('Заказчик S-1');
  fireEvent.change(customer, { target: { value: 'Другой' } });
  fireEvent.click(await screen.findByText('Указать «Другой»'));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/stage', { customer: 'Другой' }));
});

it('параметры открывают актуальные значения без старого выбора режима и общей галочки', async () => {
  await screen.findByText('P-2');
  fireEvent.click(document.querySelector('tr[data-row-key="foreign"] [data-tour="backlog-gear"]')!);
  const dialog = await screen.findByRole('dialog');
  expect(dialog.querySelector('[role=switch]')).toBeNull();
  expect(dialog.textContent).not.toContain('По эпикам');
  await waitFor(() => expect(dialog.querySelector('input[value="4"]:disabled')).toBeTruthy());
  expect(dialog.querySelector('input:not(:disabled)')).toBeNull();
  expect(dialog.textContent).not.toContain('Редактировать исходные часы');
});

it('параметры владельца сохраняют только изменённое поле расчёта', async () => {
  await screen.findByText('P-1');
  fireEvent.click(document.querySelector('tr[data-row-key="other"] [data-tour="backlog-gear"]')!);
  const input = await screen.findByDisplayValue('5');
  const dialog = screen.getByRole('dialog');
  expect(dialog.querySelectorAll('input')).toHaveLength(4);
  fireEvent.change(input, { target: { value: '7' } });
  fireEvent.blur(input);
  fireEvent.click(screen.getByText('Сохранить'));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/other', { duration_analyst_days: 7 }));
});

it('на этапе можно исправить исходные часы, нельзя менять общие параметры и участие команды', async () => {
  await screen.findByText('S-1');
  fireEvent.click(document.querySelector('tr[data-row-key="stage"] [data-tour="backlog-gear"]')!);
  await screen.findByText('Редактировать исходные часы');
  const dialog = screen.getByRole('dialog');
  expect(dialog.querySelector('input,[role=switch]')).toBeNull();
  expect(dialog.textContent).toContain('В сценарий входит весь проект');
});

it('показывает текущих участников и этапы утверждённого проекта без второй оценки', async () => {
  fireEvent.click(await screen.findByText(/Утверждённые \(2\)/));
  const stage = (await screen.findByText('S-2')).closest('tr')!;
  const row = document.querySelector('tr[data-row-key="whole"]')!;
  expect(row.textContent).toContain('По этапу S-2');
  expect(row.textContent).toContain('100 ч');
  for (const person of Object.values(people)) {
    expect(row.textContent).toContain(person);
    expect(stage.textContent).toContain(person);
  }
  expect(stage.textContent).toContain('Delivery');
  expect(stage.textContent).not.toContain('0 ч');
  expect(stage.querySelector('input, [data-tour="backlog-gear"]')).toBeNull();
  fireEvent.click(row.querySelector('[aria-label="Свернуть P-1"]')!);
  expect(row.querySelector('[aria-label="Развернуть P-1"]')).toBeTruthy();
});

it('показывает ответственных на утверждённом Delivery, разрешает править только исходные данные этапа', async () => {
  fireEvent.click(await screen.findByText(/Утверждённые \(2\)/));
  await screen.findByText('D-1');
  const row = document.querySelector('tr[data-row-key="delivery"]')!;
  expect(parseInt(row.closest('table')!.style.width)).toBeLessThanOrEqual(1600);
  expect(row.querySelector('[aria-label="Аналитик D-1"]')).toBeTruthy();
  expect(row.querySelector('[aria-label="Разработчик D-1"]')).toBeTruthy();
  expect(row.querySelector('[role=switch]')).toBeNull();
  expect(row.querySelector('.backlog-scenarios .ant-tag')?.textContent).toBe(approved.approved_scenarios[0].name);
  const customer = screen.getByLabelText('Заказчик D-1');
  fireEvent.change(customer, { target: { value: 'Новый заказчик' } });
  fireEvent.click(await screen.findByText('Указать «Новый заказчик»'));
  await waitFor(() => expect(api.patch).toHaveBeenCalledWith('/backlog/delivery', { customer: 'Новый заказчик' }));
  expect(api.patch).toHaveBeenCalledTimes(1);
});

it('у строки из Jira нет кнопки удаления, остаётся архив', async () => {
  await screen.findByText('I-1');
  const row = document.querySelector('tr[data-row-key="plain"]')!;
  expect(row.querySelector('.anticon-inbox')).not.toBeNull();
  expect(row.querySelector('.anticon-delete')).toBeNull();
});
