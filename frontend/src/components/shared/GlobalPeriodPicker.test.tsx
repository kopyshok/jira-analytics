// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { GlobalPeriodFilterProvider } from './GlobalPeriodFilterProvider';
import GlobalPeriodPicker from './GlobalPeriodPicker';

vi.mock('../../hooks/useAuth', () => {
  const user = { id: 'tester' };
  return { useAuth: () => ({ user }) };
});
vi.mock('../../api/client', () => ({ api: { get: vi.fn(), put: vi.fn() } }));

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.get).mockResolvedValue({ year: 2026, quarter: 4, month: 12 });
  vi.mocked(api.put).mockResolvedValue({});
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function showPicker() {
  render(<QueryClientProvider client={new QueryClient()}>
    <GlobalPeriodFilterProvider><GlobalPeriodPicker /></GlobalPeriodFilterProvider>
  </QueryClientProvider>);
  await screen.findByText('дек');
}

it('переходит через Новый год в обе стороны и снимает выбор месяца', async () => {
  await showPicker();
  fireEvent.click(screen.getByRole('button', { name: 'Следующий квартал' }));
  expect(screen.getByText('Q1 2027')).toBeTruthy();
  expect(screen.getByText('Весь квартал')).toBeTruthy();
  await waitFor(() => expect(api.put).toHaveBeenLastCalledWith('/users/me/period', { year: 2027, quarter: 1 }));
  fireEvent.click(screen.getByRole('button', { name: 'Предыдущий квартал' }));
  expect(screen.getByText('Q4 2026')).toBeTruthy();
  await waitFor(() => expect(api.put).toHaveBeenLastCalledWith('/users/me/period', { year: 2026, quarter: 4 }));
});

it('выбирает квартал другого года без сохранения промежуточного периода', async () => {
  await showPicker();
  fireEvent.click(screen.getByRole('button', { name: /Выбрать квартал/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Q2 2025' }));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith('/users/me/period', { year: 2025, quarter: 2 }));
  expect(api.put).toHaveBeenCalledTimes(1);
});

it('при быстрых нажатиях сразу меняет квартал, сохраняет выбор по порядку', async () => {
  let finish!: () => void;
  vi.mocked(api.put).mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve; }));
  await showPicker();
  const next = screen.getByRole('button', { name: 'Следующий квартал' });
  fireEvent.click(next);
  await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
  fireEvent.click(next);
  await act(async () => { fireEvent.click(next); });
  expect(screen.getByText('Q3 2027')).toBeTruthy();
  expect(api.put).toHaveBeenCalledTimes(1);
  finish();
  await waitFor(() => expect(api.put).toHaveBeenLastCalledWith('/users/me/period', { year: 2027, quarter: 3 }));
  expect(api.put).toHaveBeenCalledTimes(2);
});
