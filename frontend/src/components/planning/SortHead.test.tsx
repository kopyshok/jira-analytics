// @vitest-environment jsdom
import { StrictMode } from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { SortHead, SortNote } from './SortHead';
import { useScenarioSort } from '../../hooks/useScenarioSort';
import { sortColumns, type SortContext } from '../../utils/allocationSort';
import type { AllocationResponse } from '../../types/api';

type Item = { id: string; priority: number | null; total?: number; cost?: number };
const alloc = (r: Item) => ({
  id: r.id, title: r.id, priority: r.priority, included: false,
  estimate_analyst_hours: r.total ?? 0, estimate_dev_hours: 0, estimate_qa_hours: 0, estimate_opo_hours: 0,
  override_estimate_analyst_hours: null, override_estimate_dev_hours: null,
  override_estimate_qa_hours: null, override_estimate_opo_hours: null,
  finance: r.cost == null ? undefined : { dev_cost: r.cost },
}) as AllocationResponse;

const ctx: SortContext = { opoOff: false, groups: [] };
const FINANCE = [{ key: 'dev_cost', label: 'Стоимость разработки' }];

/** Список сценария в миниатюре: шапка с сортировкой и строки двух секций групп. */
function List({ groups, scope = 's1', finance = true }: { groups: Item[][]; scope?: string | null; finance?: boolean }) {
  const sections = groups.map((list, i) => {
    const items = list.map(alloc);
    return { id: String(i), name: `Группа ${i}`, items, rows: items.map(a => ({ key: a.id, included: a.included, items: [a] })) };
  });
  const columns = sortColumns(false, false, finance ? FINANCE : []);
  // Как на странице: новые ссылки на каждый рендер не должны сбрасывать зафиксированный порядок.
  const p = useScenarioSort(sections, columns, ctx, scope);
  return (
    <>
      <SortNote p={p} />
      <SortHead p={p} sortKey="priority" title="Приоритет">Приор.</SortHead>
      <SortHead p={p} sortKey="total">Всего часов</SortHead>
      {finance && <SortHead p={p} sortKey="finance:dev_cost">Стоимость разработки</SortHead>}
      <ul>
        {p.sections.flatMap(sec => sec.rows.map(r => <li key={r.key}>{r.key}</li>))}
      </ul>
    </>
  );
}

const A: Item[] = [{ id: 'a', priority: 3, total: 10 }, { id: 'b', priority: null, total: 30 }, { id: 'c', priority: 1, total: 20 }];
const B: Item[] = [{ id: 'd', priority: 2, cost: 5 }, { id: 'e', priority: 1, cost: 9 }];
const order = () => screen.getAllByRole('listitem').map(li => li.textContent).join('');
const head = (name: RegExp) => screen.getByRole('button', { name });
const show = (groups: Item[][], extra: { scope?: string | null; finance?: boolean } = {}) =>
  <StrictMode><List groups={groups} {...extra} /></StrictMode>;

beforeEach(() => localStorage.clear());
afterEach(cleanup);

it('щелчки по заголовку: по возрастанию, по убыванию, ручной порядок — внутри каждой секции', () => {
  render(show([A, B]));
  expect(order()).toBe('abcde');
  expect(screen.queryByText(/Сортировка:/)).toBeNull();

  fireEvent.click(head(/Приор\./));
  expect(order()).toBe('cabed'); // пустой приоритет — в конце своей секции
  expect(head(/Приор\./).getAttribute('data-sort')).toBe('asc');
  expect(screen.getByText(/Сортировка: Приоритет ↑/)).toBeTruthy();

  fireEvent.click(head(/Приор\./));
  expect(order()).toBe('acbde');
  expect(head(/Приор\./).getAttribute('data-sort')).toBe('desc');

  fireEvent.click(head(/Приор\./));
  expect(order()).toBe('abcde');
  expect(head(/Приор\./).getAttribute('data-sort')).toBeNull();
});

it('другая колонка начинает с возрастания; стрелка — только у неё; заголовок работает с клавиатуры', () => {
  render(show([A, B]));
  fireEvent.click(head(/Приор\./));
  fireEvent.keyDown(head(/Всего часов/), { key: 'Enter' });
  expect(order()).toBe('acbde');
  expect(head(/Приор\./).getAttribute('data-sort')).toBeNull();
  expect(head(/Всего часов/).getAttribute('data-sort')).toBe('asc');
  fireEvent.click(head(/Стоимость разработки/));
  expect(order()).toBe('abcde'); // в первой секции значений нет — порядок ручной
  fireEvent.click(head(/Стоимость разработки/));
  expect(order()).toBe('abced');
});

it('правка значения строку не двигает; «пересортировать» ставит её на место', () => {
  const view = render(show([A, B]));
  fireEvent.click(head(/Приор\./));
  expect(order()).toBe('cabed');

  // Приоритет «a» поменяли с 3 на 0 — она остаётся второй.
  const edited = [{ ...A[0], priority: 0 }, A[1], A[2]];
  view.rerender(show([edited, B]));
  expect(order()).toBe('cabed');
  fireEvent.click(screen.getByRole('button', { name: 'пересортировать' }));
  expect(order()).toBe('acbed');
  expect(screen.queryByRole('button', { name: 'пересортировать' })).toBeNull();

  // Новая строка встаёт в конец секции, пока порядок не пересчитан.
  view.rerender(show([[{ id: 'z', priority: 0 }, ...edited], B]));
  expect(order()).toBe('acbzed');
});

it('«сбросить» возвращает ручной порядок', () => {
  render(show([A, B]));
  fireEvent.click(head(/Всего часов/));
  fireEvent.click(head(/Всего часов/));
  expect(order()).toBe('bcade');
  fireEvent.click(screen.getByRole('button', { name: 'сбросить' }));
  expect(order()).toBe('abcde');
  expect(screen.queryByText(/Сортировка:/)).toBeNull();
});

it('выбор запоминается в браузере; другой сценарий сортируется заново', () => {
  const first = render(show([A, B]));
  fireEvent.click(head(/Приор\./));
  fireEvent.click(head(/Приор\./));
  first.unmount();

  // Данные ещё грузятся — порядок фиксируется, когда они пришли.
  const view = render(show([], { scope: null }));
  view.rerender(show([A, B]));
  expect(order()).toBe('acbde');
  expect(screen.getByText(/Сортировка: Приоритет ↓/)).toBeTruthy();

  view.rerender(show([[...A].reverse(), B], { scope: 's2' }));
  expect(order()).toBe('acbde');
});

it('колонку скрыли — сортировки по ней нет, вернули — снова есть', () => {
  const view = render(show([A, B]));
  fireEvent.click(head(/Стоимость разработки/));
  fireEvent.click(head(/Стоимость разработки/));
  expect(order()).toBe('abced');
  view.rerender(show([A, B], { finance: false }));
  expect(order()).toBe('abcde');
  expect(screen.queryByText(/Сортировка:/)).toBeNull();
  view.rerender(show([A, B], { finance: true }));
  expect(order()).toBe('abced');
});
