// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { AbsenceReason, EmployeeResponse } from '../types/api';
import { checkRows, guess, iso, makeDrafts, markers, matchName } from './absenceImportUtils';
import AbsenceImport from './AbsenceImport';

vi.mock('../api/client', () => ({ api: { post: vi.fn() } }));
vi.mock('../hooks/useAiEnabled', () => ({ useAiEnabled: () => ({ enabled: false }) }));

const employee: EmployeeResponse = {
  id: 'one', display_name: 'Иванов Иван Петрович', teams: [{ team: 'ERP', is_primary: true }],
  jira_account_id: 'ivan', is_active: true, email: null, avatar_url: null, role: null, team: 'ERP',
};
const sheet = {
  name: 'Лист', header: 0, signature: 'abc', colors: {}, mapping: null,
  rows: [['Сотрудник', 'Начало', 'Конец'], ['Иванов И.П.', '03.01.2027', '14.01.2027']],
};

it('не выбирает однофамильца и не исправляет невозможную дату', () => {
  expect(matchName('Иванов И.', [employee, { ...employee, id: 'two' }])).toBeUndefined();
  expect(iso('31.02.2027')).toBe('');
  expect(iso('29.02.2028')).toBe('2028-02-29');
});

it('сопоставляет полное ФИО с уникальной парой фамилия и имя без отчества', () => {
  const short = { ...employee, display_name: 'Иванов Иван' };
  expect(matchName('Иванов Иван Петрович', [short])).toBe('one');
  expect(matchName('Иванов Иван Петрович', [short, { ...short, id: 'two' }])).toBeUndefined();
  expect(matchName('Иванов Иван Сергеевич', [employee])).toBeUndefined();
  expect(matchName('Иванов И.П.', [short])).toBeUndefined();
});

it('отмечает повтор и пересечение по граничному дню', () => {
  const [row] = makeDrafts(sheet, guess(sheet), [employee]);
  expect(checkRows([row, row, { ...row, start_date: '2027-01-14' }], [employee], 'ERP', []))
    .toEqual(['', 'Дубль', 'Пересечение']);
});

it('собирает календарь по заливке или тексту, сохраняя разрыв', () => {
  const calendar = { ...sheet,
    rows: [['ФИО', '2027-01-01', '2027-01-02', '2027-01-03', '2027-01-04'], ['Иванов', '', '', 'О', '']],
    colors: { '1:1': '#123456', '1:2': '#123456', '1:4': '#123456' },
  };
  expect(markers(calendar, 0)).toEqual(['color:#123456', 'text:О']);
  const periods = makeDrafts(calendar, { ...guess(calendar), marker: 'color:#123456' }, [employee]);
  expect(periods.map(p => [p.start_date, p.end_date])).toEqual([
    ['2027-01-01', '2027-01-02'], ['2027-01-04', '2027-01-04'],
  ]);
  expect(makeDrafts(calendar, { ...guess(calendar), marker: 'text:О' }, [employee])[0].start_date).toBe('2027-01-03');
});

it('показывает файл и отправляет только проверенные периоды после подтверждения', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.post).mockResolvedValueOnce([sheet]).mockResolvedValueOnce({ created: 1 });
  const reason = { id: 'vac', label: 'Отпуск', is_planned: true } as AbsenceReason;
  const view = render(<QueryClientProvider client={new QueryClient()}><App>
    <AbsenceImport employees={[employee]} absences={[]} selectedTeams={['ERP']} reasons={[reason]} />
  </App></QueryClientProvider>);
  fireEvent.click(screen.getByText('Импорт отпусков из Excel'));
  fireEvent.change(document.querySelector('input[type=file]')!, { target: { files: [new File(['test'], 'test.xlsx')] } });
  await screen.findByText(/Проверьте строку/);
  expect(screen.getByText('Файл: test.xlsx')).toBeTruthy();
  fireEvent.click(screen.getByText('Проверить строки'));
  await screen.findByText('Готово');
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText('Добавить · 1'));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith('/capacity/absences/import', expect.objectContaining({
    team: 'ERP', rows: [{ employee_id: 'one', start_date: '2027-01-03', end_date: '2027-01-14' }],
  })));
  view.unmount();
  vi.unstubAllGlobals();
});
