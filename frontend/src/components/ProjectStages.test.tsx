// @vitest-environment jsdom
import { useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { stageWarning, useProjectStages, type Stage } from '../hooks/useProjectStages';
import { StageChecks, StageEditor, StageManager } from './ProjectStages';

vi.mock('../api/client', () => ({ api: { get: vi.fn(), put: vi.fn() } }));

const delivery: Stage = {
  key: 'T-1', title: 'Внедрение', parent: 'R-1', parent_title: 'Инициатива',
  done: false, kind: null, category: 'quarterly_tasks', version: null, hours: 2,
  peer: null, standalone: false, expected: null, plans: ['2027-Q2'], jira_links: ['T-2'],
};
const discovery: Stage = { ...delivery, key: 'T-2', title: 'Обследование', category: 'research_discovery', plans: [], jira_links: ['T-1'] };

it('напоминает в ожидаемом квартале, не тревожит после отказа от реализации', () => {
  const row: Stage = { ...discovery, kind: 'discovery', expected: '2027-Q2' };
  expect(stageWarning(row, [], '2027-Q1')).toBe('');
  expect(stageWarning(row, [], '2027-Q2')).toContain('Delivery');
  expect(stageWarning({ ...row, standalone: true }, [], '2027-Q3')).toBe('');
});

it('в сценарии учитывает готовность предыдущего этапа', () => {
  const row: Stage = { ...delivery, kind: 'delivery', peer: discovery.key };
  expect(stageWarning(row, [discovery], '2027-Q2', new Set([row.key]))).toContain('не завершён');
  expect(stageWarning(row, [{ ...discovery, done: true }], '2027-Q2', new Set([row.key]))).toBe('');
  expect(stageWarning(delivery, [discovery], '2027-Q2')).toContain('T-2');
});

function Backlog() {
  const data = useProjectStages('ERP');
  const [row, edit] = useState<Stage | null>(null);
  return <>
    <StageManager team="ERP" teams={['ERP']} data={data} onEdit={edit} onTeam={() => {}} />
    {row && <StageEditor row={row} team="ERP" data={data} close={() => edit(null)} />}
  </>;
}

it('проверяет открытые этапы выбранного проекта и скрывает замечания за пределами подбора', async () => {
  vi.mocked(api.get).mockResolvedValue({
    items: [{ ...delivery, kind: 'delivery', peer: discovery.key },
      { ...discovery, kind: 'discovery', peer: delivery.key },
      { ...delivery, key: 'T-3', parent: 'R-9', kind: 'delivery', expected: '2027-Q1' }],
    missing: [{ key: 'R-2' }, { key: 'R-9' }], orphans: [{ key: 'R-8' }],
  });
  const view = render(<QueryClientProvider client={new QueryClient()}>
    <StageChecks team="ERP" year={2027} quarter="Q2"
      allocations={[{ jira_key: 'R-1', included: true }, { jira_key: 'R-2', included: false }]} />
  </QueryClientProvider>);
  expect(await screen.findByText('Проверьте порядок этапов в квартале')).toBeTruthy();
  expect(screen.queryByText(/R-2|нельзя отметить/)).toBeNull();
  expect(screen.queryByText(/R-9|R-8|T-3/)).toBeNull();
  view.unmount();
});

it('связывает эпики по выбору руководителя, без автосохранения подсказки Jira', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  vi.mocked(api.get).mockResolvedValue({ items: [delivery, discovery], missing: [] });
  vi.mocked(api.put).mockResolvedValue({ ok: true });
  const view = render(<QueryClientProvider client={new QueryClient()}><App><Backlog /></App></QueryClientProvider>);
  fireEvent.click(screen.getByText(/Этапы проекта/));
  fireEvent.click((await screen.findAllByText('Указать этап'))[0]);
  fireEvent.click(await screen.findByText('Delivery'));
  fireEvent.click(await screen.findByText('Связать с эпиком Discovery'));
  const select = document.querySelector('.ant-modal .ant-select')!;
  fireEvent.mouseDown(select.querySelector('input')!);
  fireEvent.click(await screen.findByText(/T-2 · Связь Jira/));
  expect(api.put).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('Сохранить'));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith('/backlog/stages/T-1',
    expect.objectContaining({ team: 'ERP', kind: 'delivery', peer: 'T-2' })));
  view.unmount();
  vi.unstubAllGlobals();
});
