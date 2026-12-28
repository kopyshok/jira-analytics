// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import dayjs from 'dayjs';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import HoursBalanceModal from './HoursBalanceModal';
import HoursBalanceWidget from './HoursBalanceWidget';

vi.mock('../../api/client', () => ({ api: { get: vi.fn(), put: vi.fn() } }));
vi.mock('../../hooks/useGlobalTeamFilter', () => ({
  useGlobalTeamFilter: () => ({ selectedTeams: [], selectedSubgroups: [] }),
}));
vi.mock('../../hooks/useGlobalPeriod', () => ({
  useGlobalPeriod: () => ({ period: { year: 2026, quarter: 1 } }),
}));

const BASE = '/analytics/dashboard/hours-balance';

const person = (id: string, name: string, extra: object = {}) => ({
  id, full_name: name, role_label: 'Аналитик', avatar_url: null, initials: 'ТТ',
  balance_hours: 2, overtime_days: 1, overtime_hours: 2, skip_days: 0, skip_hours: 0,
  sparkline: [0, 2], left_at: null, paid_days: 0, paid_hours: 0, reset_date: null, ...extra,
});

const LIST = {
  period: { from: '2026-01-01', to: '2026-02-28', working_days: 40 },
  team_summary: { employees_count: 2, overtime_hours: 4, skip_hours: 0, net_balance: 4, paid_hours: 6 },
  employees: [
    person('e1', 'Тестов Пётр', { paid_days: 1, paid_hours: 6 }),
    person('e2', 'Иванова Анна', { reset_date: '2026-02-01' }),
  ],
  subgroup_flow: [],
};

const DETAIL = {
  employee: { id: 'e1', full_name: 'Тестов Пётр', role_label: 'Аналитик', team_label: null, avatar_url: null, initials: 'ТП' },
  period: { from: '2026-02-01', to: '2026-02-28', working_days: 2 },
  kpi: { balance_hours: 2, overtime_days: 1, overtime_hours: 2, skip_days: 0, skip_hours: 0, paid_days: 1, paid_hours: 6 },
  monthly: [{ year: 2026, month: 2, label: 'Фев', balance: 2, overtime_days: 1, skip_days: 0 }],
  days: [
    { day: '2026-02-03', norm: 8, fact: 10, delta: 2, kind: 'overtime', absence_label: null, paid_hours: 0 },
    { day: '2026-02-07', norm: 0, fact: 6, delta: 0, kind: 'paid', absence_label: null, paid_hours: 6, paid_by: 'Руководитель', paid_at: '2026-02-09T10:00:00' },
    // часы поправили после отметки: переработки нет, отметка осталась
    { day: '2026-02-10', norm: 8, fact: 8, delta: 0, kind: 'norm', absence_label: null, paid_hours: 0, paid_by: 'Руководитель', paid_at: '2026-02-12T10:00:00' },
  ],
  reset: { date: '2026-02-01', by: 'Руководитель', at: '2026-02-09T10:00:00' },
};

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.get).mockImplementation(async (path: string) => {
    if (path === BASE) return LIST;
    if (path.startsWith(`${BASE}/`)) return DETAIL;
    return {};
  });
  vi.mocked(api.put).mockResolvedValue({});
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const wrap = (node: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient()}><App>{node}</App></QueryClientProvider>);

const dayCell = (iso: string) => document.querySelector(`[data-day="${iso}"]`) as HTMLElement;

it('отмечает день переработки оплаченным', async () => {
  wrap(<HoursBalanceModal employeeId="e1" onClose={() => {}} />);
  await screen.findByText(/Баланс часов — Тестов Пётр/);
  fireEvent.click(dayCell('2026-02-03'));
  fireEvent.click(await screen.findByRole('button', { name: 'Оплачено' }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith(
    `${BASE}/e1/paid-days`, { day: '2026-02-03', paid: true },
  ));
});

it('снимает отметку с оплаченного дня', async () => {
  wrap(<HoursBalanceModal employeeId="e1" onClose={() => {}} />);
  await screen.findByText(/Баланс часов — Тестов Пётр/);
  fireEvent.click(dayCell('2026-02-07'));
  fireEvent.click(await screen.findByRole('button', { name: 'Снять отметку' }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith(
    `${BASE}/e1/paid-days`, { day: '2026-02-07', paid: false },
  ));
});

it('показывает оплаченное и сброс в окне сотрудника, меняет сброс одному человеку', async () => {
  wrap(<HoursBalanceModal employeeId="e1" onClose={() => {}} />);
  expect(await screen.findByText('1 дн / 6ч')).toBeTruthy();
  expect(screen.getByText(/Отклонения считаются с 01\.02\.2026/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Изменить дату' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Убрать сброс' }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith(
    `${BASE}/reset`, { employee_ids: ['e1'], reset_date: null },
  ));
});

it('виджет показывает оплаченное и дату счёта, сбрасывает всех показанных', async () => {
  wrap(<HoursBalanceWidget />);
  expect(await screen.findByText('Оплачено: 1 дн · 6ч')).toBeTruthy();
  expect(screen.getByText('Счёт с 01.02.26')).toBeTruthy();
  expect(screen.getByTestId('dash-balance-summary').textContent).toContain('оплачено 6ч');

  fireEvent.click(screen.getByTestId('dash-balance-reset'));
  expect(await screen.findByText(/2 сотрудник/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Сбросить' }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith(
    `${BASE}/reset`, { employee_ids: ['e1', 'e2'], reset_date: dayjs().format('YYYY-MM-DD') },
  ));
});

it('отметку «оплачено» на дне без переработки видно и можно снять', async () => {
  wrap(<HoursBalanceModal employeeId="e1" onClose={() => {}} />);
  await screen.findByText(/Баланс часов — Тестов Пётр/);
  expect(dayCell('2026-02-10').textContent).toContain('✓');
  fireEvent.click(dayCell('2026-02-10'));
  expect(await screen.findByText(/отметка ни на что не влияет/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Снять отметку' }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith(
    `${BASE}/e1/paid-days`, { day: '2026-02-10', paid: false },
  ));
});

it('в смешанном дне переработкой показана только часть без часов управления', async () => {
  vi.mocked(api.get).mockImplementation(async (path: string) => (path === BASE ? LIST : {
    ...DETAIL,
    days: [{
      day: '2026-02-03', norm: 8, fact: 13, delta: 5, overtime_hours: 2,
      kind: 'overtime', absence_label: null, paid_hours: 0,
    }],
  }));
  wrap(<HoursBalanceModal employeeId="e1" onClose={() => {}} />);
  await screen.findByText(/Баланс часов — Тестов Пётр/);
  expect(dayCell('2026-02-03').textContent).toBe('3+2');
  fireEvent.click(dayCell('2026-02-03'));
  expect(await screen.findByText(/\+2ч за 03\.02\.2026 перестанут учитываться/)).toBeTruthy();
});

it('сброс на дату позже конца окна: виджет говорит, что счёт ещё не начался', async () => {
  vi.mocked(api.get).mockResolvedValue({
    ...LIST, period: { from: '2026-03-05', to: '2026-03-03', working_days: 0 },
  });
  wrap(<HoursBalanceWidget />);
  expect(await screen.findByText(/Счёт начнётся с 05\.03\.2026/)).toBeTruthy();
  expect(screen.queryByText(/по 03\.03\.2026/)).toBeNull();
});

it('окно сброса показывает причину отказа сервера', async () => {
  // Клиент API бросает Error с текстом отказа сервера.
  vi.mocked(api.put).mockRejectedValue(
    new Error('Счёт ведётся с 01.01.2026 — более ранняя дата ничего не изменит'),
  );
  wrap(<HoursBalanceWidget />);
  fireEvent.click(await screen.findByTestId('dash-balance-reset'));
  fireEvent.click(await screen.findByRole('button', { name: 'Сбросить' }));
  expect(await screen.findByText(/Счёт ведётся с 01\.01\.2026/)).toBeTruthy();
});
