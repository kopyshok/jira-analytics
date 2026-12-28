import { describe, expect, it } from 'vitest';
import type { AllocationResponse } from '../types/api';
import { allocationsByGroup, computeDeficitByRole, demandByAssigneeRole, demandByEmployee, qaHoursOutside, reorderVisibleIds, scenarioRows, visibleAllocations } from './planning';
import { sectionId, teamGroupFilter } from './projectGroups';

const alloc = (p: Partial<AllocationResponse>): AllocationResponse =>
  ({
    included: true,
    estimate_analyst_hours: 60,
    estimate_dev_hours: 40,
    estimate_qa_hours: 20,
    estimate_opo_hours: 0,
    override_estimate_analyst_hours: null,
    override_estimate_dev_hours: null,
    override_estimate_qa_hours: null,
    override_estimate_opo_hours: null,
    opo_analyst_ratio: 0.5,
    assignee_employee_id: null,
    assignee_display_name: null,
    developer_employee_id: null,
    ...p,
  }) as AllocationResponse;

const team = [
  { employee_id: 'an', role: 'analyst', display_name: 'Фокеева Наталья' },
  { employee_id: 'dev1', role: 'dev', display_name: 'Шутов Сергей' },
  { employee_id: 'dev2', role: 'dev', display_name: 'Пряничников Алексей' },
];

describe('совместное планирование', () => {
  it('перенос меняет только видимые места своей секции и сохраняет полный набор строк', () => {
    const all = ['1', 'hidden', '2', 'other', '3'];
    const visible = ['1', '2', '3'];
    expect(reorderVisibleIds(all, visible, '3', '1')).toEqual(['3', 'hidden', '1', 'other', '2']);
    expect(reorderVisibleIds(all, visible, '1', 'other')).toBeNull();
  });
  const teams = [{ id: 'a', name: 'Первая' }, { id: 'b', name: 'Вторая' }, { id: 'c', name: 'Третья' }];
  const project = alloc({
    project_priority: true, subgroup_ids: ['a', 'b'], assignee_employee_id: 'an',
    developer_employee_id: 'dev1', subgroup_hours: {
      a: { analyst: 10, dev: 0, qa: 10, opo: 0 },
      b: { analyst: 50, dev: 40, qa: 10, opo: 0 },
    },
  });

  it('у проекта одна секция, а у каждой группы только её часть работы', () => {
    const split = allocationsByGroup([project]);
    expect(sectionId(project)).toBe('__shared__');
    expect(Object.keys(split)).toEqual(['a', 'b']);
    expect(demandByEmployee(split.a, team)).toMatchObject({ an: 10 });
    expect(demandByEmployee(split.b, team)).toMatchObject({ an: 50, dev1: 40 });
    expect(demandByEmployee([project], team)).toMatchObject({ an: 60, dev1: 40 });
  });

  it('без разбивки общая оценка учитывается один раз', () => {
    const shared = { ...project, subgroup_hours: {} };
    expect(allocationsByGroup([shared])).toEqual({ __shared__: [shared] });
  });

  it('показывает свою строку и долю общего проекта, не меняет общий план и состав участников', () => {
    const own = alloc({ subgroup_id: 'a' });
    const work = [project, own, alloc({ subgroup_id: 'b' }), alloc({ subgroup_ids: [] })];
    const shown = visibleAllocations(work, teamGroupFilter(['a', 'other'], teams));
    expect(shown).toHaveLength(2);
    expect(shown[0]).toMatchObject({ subgroup_ids: ['a', 'b'], override_estimate_analyst_hours: 10 });
    expect(shown[1]).toBe(own);
    expect(project.override_estimate_analyst_hours).toBeNull();
    expect(visibleAllocations(work, teamGroupFilter(['b', 'a'], teams))).toHaveLength(3);
    expect(visibleAllocations(work, teamGroupFilter(['__none__'], teams))).toEqual([work[3]]);
    expect(visibleAllocations(work, teamGroupFilter(['other'], teams))).toBe(work);
    expect(visibleAllocations(work, teamGroupFilter(['a', '__none__'], []))).toBe(work);
  });
});

describe('demandByEmployee', () => {
  it('часы назначенного сотрудника другой команды не переходят его тёзке', () => {
    const project = alloc({ project_priority: true, assignee_employee_id: 'external', assignee_display_name: 'Фокеева Наталья' });
    expect(demandByEmployee([project], team)).toEqual({});
    expect(demandByEmployee([{ ...project, assignee_employee_id: null }], team)).toEqual({ an: 60 });
  });

  it('разработчик из колонки получает часы разработки, аналитик — анализа', () => {
    const d = demandByEmployee(
      [alloc({ assignee_employee_id: 'an', developer_employee_id: 'dev1' })],
      team,
    );
    expect(d).toEqual({ an: 60, dev1: 40 });
  });

  it('колонка заполнена — исполнитель-разработчик идёт на анализ', () => {
    const d = demandByEmployee(
      [alloc({ assignee_employee_id: 'dev2', developer_employee_id: 'dev1' })],
      team,
    );
    expect(d).toEqual({ dev2: 60, dev1: 40 });
  });

  it('один и тот же человек в обеих колонках — только разработка', () => {
    const d = demandByEmployee(
      [alloc({ assignee_employee_id: 'dev1', developer_employee_id: 'dev1' })],
      team,
    );
    expect(d).toEqual({ dev1: 40 });
  });

  it('колонка пустая — как раньше: часы по роли исполнителя', () => {
    const d = demandByEmployee([alloc({ assignee_employee_id: 'dev1' })], team);
    expect(d).toEqual({ dev1: 40 });
  });

  it('не включённые строки не считаются', () => {
    const d = demandByEmployee(
      [alloc({ included: false, assignee_employee_id: 'an', developer_employee_id: 'dev1' })],
      team,
    );
    expect(d).toEqual({});
  });
});

it('включает в дефицит роль без сотрудников, а также с нулевой ёмкостью', () => {
  expect(computeDeficitByRole({ dev: 0, analyst: 100 }, { dev: 20, qa: 30 })).toEqual({ dev: 20, qa: 30 });
});

it('счётчики и строки считают два утверждённых этапа одного проекта за один выбор', () => {
  const project = { parent: 'P-1', parent_title: 'Пилот' };
  const stages = new Map([['A-1', project], ['A-2', project]]);
  const items = [alloc({ id: '1', jira_key: 'A-1' }), alloc({ id: '2', jira_key: 'A-2' }),
    alloc({ id: '3', included: false })];
  const rows = scenarioRows(items, stages);
  expect(rows).toHaveLength(2);
  expect(rows.filter(row => row.included)).toHaveLength(1);
  expect(rows[0].items).toHaveLength(2);
});

it('команда без учёта тестировщиков: часы тестирования не в потребности, а справочной суммой', () => {
  const row = (included: boolean) => ({
    included, estimate_analyst_hours: 10, estimate_dev_hours: 20, estimate_qa_hours: 5, estimate_opo_hours: 0,
    override_estimate_analyst_hours: null, override_estimate_dev_hours: null,
    override_estimate_qa_hours: null, override_estimate_opo_hours: null,
  }) as AllocationResponse;
  const rows = [row(true), row(true), row(false)];
  expect(demandByAssigneeRole(rows, [])).toEqual({ analyst: 20, dev: 40, qa: 10 });
  expect(demandByAssigneeRole(rows, [], false)).toEqual({ analyst: 20, dev: 40 });
  expect(qaHoursOutside(rows)).toBe(10);
});
