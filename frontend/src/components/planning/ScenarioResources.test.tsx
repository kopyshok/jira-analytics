// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App } from 'antd';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { AllocationResponse, ResourceBase, ResourceSummaryOut } from '../../types/api';
import BacklogAllocRow, { type BacklogAllocRowProps } from './BacklogAllocRow';
import ProjectGroupRow from './ProjectGroupRow';
import PlanningCapacityPanel from './PlanningCapacityPanel';
import { ResultButton } from './QuarterResults';
import ScenarioResourceSummary from './ScenarioResourceSummary';

const roles = ['analyst', 'dev', 'qa'].map(code => ({ code, label: code, counts_in_planning: true }));
const summary = {
  roles: ['analyst', 'dev'], total_by_role: { analyst: 100, dev: 100 }, total: 200,
  available_for_backlog_by_role: { analyst: 100, dev: 100 }, available_for_backlog_total: 200,
  role_employee_names: {}, work_type_rows: [], absence_days_by_employee: [], subgroups: [],
} as unknown as ResourceSummaryOut;
vi.mock('../../hooks/useRoles', () => ({ useRoles: () => ({ data: roles }) }));
vi.mock('../../hooks/usePlanning', () => ({
  useScenarioResourceSummary: () => ({ data: summary }),
  useScenarioAssigneeCandidates: () => ({}),
}));
vi.mock('./AllocationOverridePopover', () => ({ AllocationOverridePopover: () => <button>Переоценить</button> }));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const allocation = {
  id: 'a', included: true, jira_key: 'P-1', title: 'Пилот', project_priority: true, people_source_key: 'D-1',
  assignee_employee_id: 'a1', assignee_display_name: 'Ирина', developer_employee_id: 'd1',
  developer_display_name: 'Павел', customer: 'Дарья', estimate_analyst_hours: 50,
  estimate_dev_hours: 40, estimate_qa_hours: 20, estimate_opo_hours: 0,
  override_estimate_analyst_hours: null, override_estimate_dev_hours: null,
  override_estimate_qa_hours: null, override_estimate_opo_hours: null,
} as AllocationResponse;

it('утверждённые этапы показывают одну заблокированную отметку и участников выбранных этапов', () => {
  const items = [allocation, { ...allocation, developer_display_name: 'Олег' },
    { ...allocation, included: false, customer: 'Пропустить' }];
  render(<ProjectGroupRow projectKey="P-1" title="Пилот" items={items} roles={[]}
    gridTemplate="" gridGap={8} opoOff />);
  const check = screen.getByRole('checkbox') as HTMLInputElement;
  expect(check.checked).toBe(true);
  expect(check.disabled).toBe(true);
  expect(screen.getByText('Ирина')).toBeTruthy();
  expect(screen.getByText('Павел, Олег')).toBeTruthy();
  expect(screen.getByText('Дарья')).toBeTruthy();
  expect(screen.queryByText('Пропустить')).toBeNull();
  expect(screen.getByText('220 ч')).toBeTruthy();
});

it('показывает действия под данными проекта сразу, без меток проекта и Change', () => {
  const props = { alloc: { ...allocation, cost_type: 'Change', status: 'В работе' }, isDraft: true, roles: [],
    registerRef: vi.fn(), teamAssigneeOptions: [], customerOptions: [], onToggle: vi.fn(),
    projectAction: <ResultButton scenarioId="s" allocId="a" team="A" draft /> } as unknown as BacklogAllocRowProps;
  const { container } = render(<BacklogAllocRow {...props} />);
  const button = screen.getByRole('button', { name: 'Результат' });
  expect(container.querySelector('.backlog-row > .ba-actions')?.contains(button)).toBe(true);
  expect(screen.queryByText(/^проект$/i)).toBeNull();
  expect(screen.queryByText(/^change$/i)).toBeNull();
  expect(screen.getByText('В работе')).toBeTruthy();
  expect(screen.getByText('P-1')).toBeTruthy();
  fireEvent.click(button);
  expect(screen.getByText('Загружаем результат…')).toBeTruthy();
  expect(props.onToggle).not.toHaveBeenCalled();
});

it('требует описание сдачи только пока не выбран этап', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  render(<QueryClientProvider client={new QueryClient()}><App>
    <ResultButton scenarioId="s" allocId="a" team="A" draft row={{
      key: 'P-1', title: 'Пилот', team: 'A', mode: 'work', goal: '', ids: [], version: null,
      end: '2027-03-31', status: 'work', total: 0, done: 0,
      options: [{ id: 'e', key: 'E-1', title: 'Внедрение', status: 'Backlog', closed: null, done: false,
        kind: 'delivery', hours: null, due: null }],
    }} />
  </App></QueryClientProvider>);
  fireEvent.click(screen.getByText('Результат'));
  fireEvent.click(await screen.findByText('Сдать в квартале'));
  const save = screen.getByText('Сохранить').closest('button')!;
  const epic = screen.getByText('E-1');
  expect(save.disabled).toBe(true);
  fireEvent.click(epic);
  expect(save.disabled).toBe(false);
  fireEvent.click(epic);
  expect(save.disabled).toBe(true);
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Сверка работает' } });
  expect(save.disabled).toBe(false);
});

it('свободные места в ячейках проекта переключают отметку один раз', () => {
  const props = { alloc: { ...allocation, priority: 4, included: false }, isDraft: true, roles: [],
    registerRef: vi.fn(), teamAssigneeOptions: [], customerOptions: [], onToggle: vi.fn(), jiraBaseUrl: 'https://jira.invalid',
    projectAction: <button onClick={e => e.stopPropagation()}>Оценить</button> } as unknown as BacklogAllocRowProps;
  render(<BacklogAllocRow {...props} />);
  const checkbox = screen.getByRole('checkbox');
  const label = checkbox.closest('label')!;
  const priority = screen.getByRole('spinbutton');
  const action = screen.getByText('Оценить');
  for (const cell of [action.parentElement!, priority.closest('.backlog-row > div')!, label.parentElement!,
    screen.getByText('Пилот'), label, checkbox]) {
    vi.mocked(props.onToggle).mockClear();
    fireEvent.click(cell);
    expect(props.onToggle).toHaveBeenCalledExactlyOnceWith(props.alloc);
  }
  vi.mocked(props.onToggle).mockClear();
  fireEvent.click(priority);
  fireEvent.click(screen.getByRole('button', { name: 'Приоритет: прибавить 1' }));
  fireEvent.click(action);
  fireEvent.click(screen.getByText('P-1'));
  fireEvent.click(screen.getByText('Дарья'));
  fireEvent.click(screen.getByTitle('Перетащить'));
  expect(props.onToggle).not.toHaveBeenCalled();
});

it('в черновике приоритет проекта правится, следующее сохранение несёт уже сохранённое значение', async () => {
  const saved: Array<() => void> = [];
  const onPriorityChange = vi.fn(() => new Promise<void>(resolve => saved.push(resolve)));
  const props = { alloc: { ...allocation, priority: 4 }, isDraft: true, roles: [], registerRef: vi.fn(),
    teamAssigneeOptions: [], customerOptions: [], onToggle: vi.fn(), onPriorityChange } as unknown as BacklogAllocRowProps;
  render(<BacklogAllocRow {...props} />);
  const up = screen.getByRole('button', { name: 'Приоритет: прибавить 1' });
  fireEvent.click(up);
  fireEvent.click(up);
  expect(onPriorityChange).toHaveBeenCalledExactlyOnceWith(props.alloc, 5, 4);
  saved[0]();
  await waitFor(() => expect(onPriorityChange).toHaveBeenLastCalledWith(props.alloc, 6, 5));
  expect((screen.getByRole('spinbutton') as HTMLInputElement).value).toBe('6');
  expect(props.onToggle).not.toHaveBeenCalled();
});

it('в утверждённом сценарии приоритет проекта тоже правится, остальное защищено', () => {
  const props = { alloc: { ...allocation, priority: 4 }, isDraft: false, roles: [], registerRef: vi.fn(),
    teamAssigneeOptions: [], customerOptions: [], onPriorityChange: vi.fn() } as unknown as BacklogAllocRowProps;
  render(<BacklogAllocRow {...props} />);
  fireEvent.click(screen.getByRole('button', { name: 'Приоритет: убавить 1' }));
  expect(props.onPriorityChange).toHaveBeenCalledExactlyOnceWith(props.alloc, 3, 4);
  expect(screen.queryAllByRole('combobox')).toHaveLength(0);
  expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(true);
});

it('нажатие на старый проект в черновике сначала запрашивает подтверждение', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const remove = vi.fn();
  render(<ProjectGroupRow projectKey="P-1" title="Пилот" items={[allocation]} roles={[]}
    gridTemplate="" gridGap={8} opoOff onRemove={remove} />);
  fireEvent.click(screen.getByText('Пилот'));
  expect(await screen.findByText('Убрать P-1 из черновика?')).toBeTruthy();
  fireEvent.click(screen.getByText('Отмена'));
  expect(remove).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: 'Отмена' })).toBeNull();
});

it('в черновике доступны участники проекта, выбор заказчика клавиатурой не меняет отметку проекта', async () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  const props = { alloc: { ...allocation, issue_id: 'p', subgroup_id: 'g' }, isDraft: true,
    subgroupOptions: [{ value: 'g', label: 'Группа' }], roles: [], registerRef: vi.fn(), continuationInfo: { is_continuation: true },
    customerOptions: [{ value: 'Инна' }],
    teamAssigneeOptions: [], onPersonChange: vi.fn(), onToggle: vi.fn() } as unknown as BacklogAllocRowProps;
  render(<BacklogAllocRow {...props} />);
  expect(screen.getAllByRole('combobox')).toHaveLength(3);
  expect(screen.queryByText('Переоценить')).toBeNull();
  expect(screen.queryByText(/продолжение/)).toBeNull();
  expect(screen.getAllByTitle(/для черновиков команды за квартал сценария/)).toHaveLength(3);
  for (const name of ['Ирина', 'Павел', 'Группа']) expect(screen.getByText(name)).toBeTruthy();
  const customer = screen.getByRole('combobox', { name: 'Заказчик P-1' });
  fireEvent.click(customer);
  fireEvent.change(customer, { target: { value: 'Инн' } });
  await screen.findByTitle('Инна');
  fireEvent.keyDown(customer, { key: 'Enter', keyCode: 13 });
  expect(props.onPersonChange).toHaveBeenCalledExactlyOnceWith(props.alloc, 'customer', 'Инна');
  expect(props.onToggle).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('checkbox'));
  expect(props.onToggle).toHaveBeenCalledExactlyOnceWith(props.alloc);
});

it('участники доступны для правки в черновике без этапов, утверждённый проект защищён', () => {
  const props = { alloc: allocation, isDraft: false, roles: [],
    registerRef: vi.fn(), teamAssigneeOptions: [], customerOptions: [] } as unknown as BacklogAllocRowProps;
  const { rerender } = render(<BacklogAllocRow {...props} />);
  expect(screen.queryAllByRole('combobox')).toHaveLength(0);
  expect(screen.getByText('Дарья')).toBeTruthy();
  rerender(<BacklogAllocRow {...props} isDraft alloc={{ ...allocation, people_source_key: null }} />);
  expect(screen.getAllByRole('combobox')).toHaveLength(3);
  expect(screen.getByLabelText('Заказчик P-1')).toBeTruthy();
});

it('обычные задачи сохраняют выбор участников и переоценку', () => {
  const props = { alloc: { ...allocation, project_priority: false }, isDraft: true, roles: [],
    registerRef: vi.fn(), teamAssigneeOptions: [], customerOptions: [] } as unknown as BacklogAllocRowProps;
  render(<BacklogAllocRow {...props} />);
  expect(screen.getAllByRole('combobox')).toHaveLength(3);
  expect(screen.getByText('Переоценить')).toBeTruthy();
});

it('проект без этапов можно включить галочкой и нажатием на строку', () => {
  const props = { alloc: { ...allocation, included: false, people_source_key: null }, isDraft: true, roles: [],
    registerRef: vi.fn(), teamAssigneeOptions: [], customerOptions: [], onToggle: vi.fn(), noStages: true } as unknown as BacklogAllocRowProps;
  render(<BacklogAllocRow {...props} />);
  expect(screen.getByText('Без этапов')).toBeTruthy();
  const box = screen.getByRole('checkbox') as HTMLInputElement;
  expect(box.disabled).toBe(false);
  fireEvent.click(screen.getByText('Пилот'));
  expect(props.onToggle).toHaveBeenCalledExactlyOnceWith(props.alloc);
  fireEvent.click(box);
  expect(props.onToggle).toHaveBeenCalledTimes(2);
});

it('верх и правая панель пересчитывают дефицит даже без тестировщиков и без внешнего QA', () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  const base = { employees: [], role_totals: {} } as unknown as ResourceBase;
  const client = new QueryClient();
  const view = (allocations: AllocationResponse[]) => (
    <QueryClientProvider client={client}>
      <ScenarioResourceSummary scenarioId="s" enabled allocations={allocations} employees={base.employees} />
      <PlanningCapacityPanel resourceBase={base} summary={summary} scenarioId="s" quarter="1"
        allocations={allocations} includedCount={allocations.filter(a => a.included).length} />
    </QueryClientProvider>
  );
  const { rerender } = render(view([allocation]));
  expect(screen.getByText('-20 ч')).toBeTruthy();
  expect(screen.getByText('90 ч')).toBeTruthy();
  expect(screen.getByText(/Перегруз по одной/)).toBeTruthy();
  expect(screen.getByTestId('capacity-qa-demand').textContent).toBe('20');
  expect(screen.queryByText('загрузка 0%')).toBeNull();
  rerender(view([{ ...allocation, assignee_role: 'consultant' }]));
  expect(screen.getByText('-50 ч')).toBeTruthy();
  expect(screen.getByTestId('capacity-consultant-demand').textContent).toBe('50');
  expect(screen.getByTestId('capacity-analyst-demand').textContent).toBe('0');
  expect(screen.getByText('90 ч')).toBeTruthy();
  rerender(view([{ ...allocation, override_estimate_qa_hours: 60 }]));
  expect(screen.getByText('-60 ч')).toBeTruthy();
  expect(screen.getByText('140 ч')).toBeTruthy();
  expect(screen.getByTestId('capacity-qa-demand').textContent).toBe('60');
  rerender(view([{ ...allocation, included: false }]));
  expect(screen.queryByText(/Перегруз по одной/)).toBeNull();
  expect(screen.getByTestId('capacity-qa-demand').textContent).toBe('0');
});

it('команда без учёта тестировщиков: их нет в плане, ролях и нехватке, часы тестирования — справочно', () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  summary.qa_counted = false;
  try {
    const base = { employees: [], role_totals: {}, qa_counted: false } as unknown as ResourceBase;
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ScenarioResourceSummary scenarioId="s" enabled allocations={[allocation]} employees={base.employees} />
        <PlanningCapacityPanel resourceBase={base} summary={summary} scenarioId="s" quarter="1"
          allocations={[allocation]} includedCount={1} />
      </QueryClientProvider>,
    );
    expect(screen.queryByTestId('capacity-qa-demand')).toBeNull();
    expect(screen.queryByText('-20 ч')).toBeNull();
    expect(screen.queryByText(/Перегруз по одной/)).toBeNull();
    // 200 доступно − 50 анализа − 40 разработки; 20 ч тестирования в план не идут.
    expect(screen.getByText('110 ч')).toBeTruthy();
    expect(screen.getByText(/Запас 110 ч/)).toBeTruthy();
    expect(screen.getByTestId('qa-outside').textContent).toBe('Тестирование 20 ч — вне расчёта');
  } finally {
    delete summary.qa_counted;
  }
});

it('финансовые колонки: заполненное поле числом, пустое прочерком', () => {
  const props = { alloc: { ...allocation, finance: { finance_dev_cost: 1250000 } }, isDraft: false, roles: [],
    registerRef: vi.fn(), teamAssigneeOptions: [], customerOptions: [], onToggle: vi.fn(),
    financeColumns: [
      { key: 'finance_dev_cost', label: 'Стоимость разработки', summable: true },
      { key: 'finance_payback_years', label: 'Окупаемость проекта, год', summable: false },
    ] } as unknown as BacklogAllocRowProps;
  render(<BacklogAllocRow {...props} />);
  expect(screen.getByTitle('Стоимость разработки').textContent).toBe((1250000).toLocaleString('ru-RU'));
  expect(screen.getByTitle('Окупаемость проекта, год').textContent).toBe('—');
});
