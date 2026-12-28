import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { PlanChild, ProjectDetail } from '../../types/projects';
import { ProjectStatusCard } from './cards/ProjectStatusCard';
import { ProjectTasksTable } from './plan/ProjectTasksTable';
import { WorkTypeRings } from './plan/WorkTypeRings';

const child = (mgmt_hours?: number): PlanChild => ({
  key: 'OS-1', title: 'Эпик', status: 'В работе', status_category: 'indeterminate',
  jira_url: null, hours: 20, mgmt_hours,
});

const detail = (mgmt_hours?: number) => ({
  child_count: 3, total_hours: 20, employee_count: 2, weeks: 4, mgmt_hours,
}) as ProjectDetail;

const rings = (mgmtHours?: number) => renderToStaticMarkup(
  <WorkTypeRings workTypes={[]} externalHours={0} mgmtHours={mgmtHours} totalPlan={null} totalFact={20} totalPct={null} />,
);

describe('часы управления на эпиках показываются отдельно от факта', () => {
  it('в задачах проекта колонка появляется только когда такие часы есть', () => {
    expect(renderToStaticMarkup(<ProjectTasksTable children={[child(8)]} />)).toContain('Управление');
    expect(renderToStaticMarkup(<ProjectTasksTable children={[child(0)]} />)).not.toContain('Управление');
  });

  it('в карточке проекта — строкой под плитками', () => {
    expect(renderToStaticMarkup(<ProjectStatusCard summary={null} detail={detail(12)} />))
      .toContain('Управление: 12 ч — вне факта проекта');
    expect(renderToStaticMarkup(<ProjectStatusCard summary={null} detail={detail()} />)).not.toContain('Управление');
  });

  it('в «Плане и сроках» — рядом с внешними часами', () => {
    expect(rings(21)).toContain('Управление');
    expect(rings(0)).not.toContain('Управление');
  });
});
