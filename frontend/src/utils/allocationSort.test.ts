import { describe, expect, it } from 'vitest';
import type { AllocationResponse } from '../types/api';
import { nextSort, orderByIds, sortColumns, sortRows, type RowSort, type SortContext, type SortRow } from './allocationSort';

const alloc = (id: string, extra: Partial<AllocationResponse> = {}) => ({
  id, title: id, jira_key: null, priority: null, included: false, status: null, status_category: null,
  assignee_display_name: null, developer_display_name: null, customer: null,
  estimate_analyst_hours: 0, estimate_dev_hours: 0, estimate_qa_hours: 0, estimate_opo_hours: 0,
  override_estimate_analyst_hours: null, override_estimate_dev_hours: null,
  override_estimate_qa_hours: null, override_estimate_opo_hours: null, opo_analyst_ratio: null,
  ...extra,
}) as AllocationResponse;
const row = (id: string, extra: Partial<AllocationResponse> = {}): SortRow => {
  const item = alloc(id, extra);
  return { included: item.included, items: [item] };
};
const ctx: SortContext = { opoOff: false, groups: [{ value: 'g1', label: 'Бета' }, { value: 'g2', label: 'Альфа' }] };
const ids = (rows: SortRow[]) => rows.map(r => r.items[0].id).join('');
const by = (rows: SortRow[], key: string, dir: RowSort['dir'] = 'asc', c = ctx) => ids(sortRows(rows, { key, dir }, c));

describe('nextSort', () => {
  it('цикл: по возрастанию, по убыванию, выкл; другая колонка начинает с возрастания', () => {
    let s = nextSort(null, 'priority');
    expect(s).toEqual({ key: 'priority', dir: 'asc' });
    s = nextSort(s, 'priority');
    expect(s).toEqual({ key: 'priority', dir: 'desc' });
    expect(nextSort(s, 'total')).toEqual({ key: 'total', dir: 'asc' });
    expect(nextSort(s, 'priority')).toBeNull();
  });
});

describe('sortColumns', () => {
  it('скрытых колонок в списке нет, финансовые добавляются', () => {
    const keys = (hasGroups: boolean, opoOff: boolean) =>
      sortColumns(hasGroups, opoOff, [{ key: 'dev_cost', label: 'Стоимость разработки' }]).map(c => c.key);
    expect(keys(true, false)).toEqual(expect.arrayContaining(['group', 'opo', 'finance:dev_cost']));
    expect(keys(false, true)).not.toEqual(expect.arrayContaining(['group']));
    expect(keys(false, true)).not.toEqual(expect.arrayContaining(['opo']));
  });
});

describe('sortRows', () => {
  it('без сортировки — тот же список', () => {
    const rows = [row('1'), row('2')];
    expect(sortRows(rows, null, ctx)).toBe(rows);
  });

  it('текст: пустые всегда в конце, регистр и ё не мешают, исходный список не меняется', () => {
    const rows = [
      row('1', { assignee_display_name: 'Яковлев' }), row('2'), row('3', { assignee_display_name: 'ёлкин' }),
      row('4', { assignee_display_name: ' ' }), row('5', { assignee_display_name: 'Егоров' }),
    ];
    expect(by(rows, 'analyst')).toBe('53124');
    expect(by(rows, 'analyst', 'desc')).toBe('13524');
    expect(ids(rows)).toBe('12345');
  });

  it('приоритет и финансы — числа, пустые в конце в обе стороны, равные — в исходном порядке', () => {
    const rows = [
      row('1', { priority: 10 }), row('2'), row('3', { priority: 2 }), row('4', { priority: 2 }),
      row('5', { priority: 1, finance: { dev_cost: 500 } }), row('6', { finance: { dev_cost: 90 } }),
    ];
    expect(by(rows, 'priority')).toBe('534126');
    expect(by(rows, 'priority', 'desc')).toBe('134526');
    expect(by(rows, 'finance:dev_cost')).toBe('651234');
    expect(by(rows, 'finance:dev_cost', 'desc')).toBe('561234');
  });

  it('включённые — первыми; название, ключ по номеру, заказчик', () => {
    const rows = [
      row('1', { title: 'Склад', jira_key: 'RFA-12', customer: 'Юг' }),
      row('2', { title: 'Аптека', jira_key: 'RFA-5', included: true }),
      row('3', { title: 'банк', jira_key: 'ERP-7', customer: 'Восток', included: true }),
    ];
    expect(by(rows, 'included')).toBe('231');
    expect(by(rows, 'included', 'desc')).toBe('123');
    expect(by(rows, 'title')).toBe('231');
    expect(by(rows, 'key')).toBe('321');
    expect(by(rows, 'customer')).toBe('312');
  });

  it('статус — по ходу работы, внутри по названию; без статуса в конце', () => {
    const rows = [
      row('1', { status: 'Готово', status_category: 'done' }), row('2'),
      row('3', { status: 'Тестирование', status_category: 'indeterminate' }),
      row('4', { status: 'Бэклог', status_category: 'new' }),
      row('5', { status: 'Анализ', status_category: 'indeterminate' }),
    ];
    expect(by(rows, 'status')).toBe('45312');
    expect(by(rows, 'status', 'desc')).toBe('13542');
  });

  it('часы по ролям и всего: переоценка главнее оценки, ноль — число; без ОПЭ его часы — в анализе и разработке', () => {
    const rows = [
      row('1', { estimate_analyst_hours: 10, estimate_dev_hours: 100, estimate_opo_hours: 40 }),
      row('2', { estimate_analyst_hours: 50, override_estimate_analyst_hours: 5, override_estimate_qa_hours: 8 }),
      row('3'),
      row('4', { estimate_analyst_hours: 25, estimate_dev_hours: 110, opo_analyst_ratio: 1 }),
    ];
    expect(by(rows, 'an')).toBe('3214');
    expect(by(rows, 'dev', 'desc')).toBe('4123');
    expect(by(rows, 'qa', 'desc')).toBe('2134');
    expect(by(rows, 'opo', 'desc')).toBe('1234');
    expect(by(rows, 'total', 'desc')).toBe('1423');
    // 40 ч ОПЭ первой строки делятся поровну: анализ 30, разработка 120.
    expect(by(rows, 'an', 'desc', { ...ctx, opoOff: true })).toBe('1423');
    expect(by(rows, 'dev', 'desc', { ...ctx, opoOff: true })).toBe('1423');
  });

  it('группа — по названию, общий проект — по списку своих групп', () => {
    const rows = [
      row('1', { subgroup_id: 'g1' }), row('2'), row('3', { subgroup_ids: ['g2', 'g1'] }), row('4', { subgroup_id: 'g2' }),
    ];
    expect(by(rows, 'group')).toBe('4312');
  });

  it('проект из этапов старого утверждения — по значениям своей строки', () => {
    const project: SortRow = {
      project: { key: 'RFA-2', title: 'Маркетплейс' }, included: true,
      items: [
        alloc('a', { jira_key: 'OS-1', title: 'Этап 1', included: true, priority: 3, estimate_dev_hours: 100,
          assignee_display_name: 'Яковлев', status: 'Готово', status_category: 'done', finance: { dev_cost: 1 } }),
        alloc('b', { jira_key: 'OS-2', title: 'Этап 2', included: true, estimate_dev_hours: 100, assignee_display_name: 'Абрамов' }),
        alloc('c', { jira_key: 'OS-3', title: 'Этап 3', estimate_dev_hours: 900 }),
      ],
    };
    const rows = [row('1', { title: 'Склад', jira_key: 'RFA-10', priority: 5, estimate_dev_hours: 150,
      assignee_display_name: 'Петров', status: 'Бэклог', status_category: 'new', finance: { dev_cost: 7 } }), project];
    const first = (key: string, dir: RowSort['dir'] = 'asc') => sortRows(rows, { key, dir }, ctx)[0] === project;
    expect(first('total', 'desc')).toBe(true); // 100 + 100 отмеченных этапов; неотмеченный не в счёт
    expect(first('dev')).toBe(false);
    expect(first('priority')).toBe(true);
    expect(first('title')).toBe(true);
    expect(first('key')).toBe(true);
    expect(first('analyst', 'desc')).toBe(true); // «Яковлев, Абрамов»
    // Статуса и финансовых значений в строке такого проекта нет — пусто, в конце.
    expect(first('status', 'desc')).toBe(false);
    expect(first('finance:dev_cost')).toBe(false);
  });
});

describe('orderByIds', () => {
  it('держит зафиксированный порядок; новые строки — в конце, в исходном порядке', () => {
    const rows = [row('1'), row('2'), row('3'), row('4')];
    expect(ids(orderByIds(rows, ['3', 'x', '1']))).toBe('3124');
    expect(ids(orderByIds(rows, []))).toBe('1234');
  });
});
