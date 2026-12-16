import type { TableColumnType } from 'antd';
import type { BacklogItemResponse as Row } from '../types/api';
import type { Stage } from '../hooks/useProjectStages';
import { projectGroupIds } from '../utils/projectGroups';

// Если в выдаче только эпики, добавляем строку для раскрытия без действий над задачей.
export function groupStages(rows: Row[] | undefined, stages: Map<string, Stage>, approved = false) {
  if (!rows) return;
  const roots = new Set(rows.map(r => r.jira_key));
  const groups = new Map<string, Row>();
  const result: Row[] = [];
  for (const row of rows) {
    const context = row.parent_context;
    const ranks = context?.project_priorities;
    const stage = (row.jira_key && stages.get(row.jira_key)) ||
      (context && ranks && row.team && row.team in ranks ? {parent:context.key, parent_title:context.title} : undefined);
    if (!stage || roots.has(stage.parent) || row.children?.length) {
      result.push(row);
      continue;
    }
    const id = 'project:' + stage.parent + ':' + (row.quarter_label ?? '');
    let parent = groups.get(id);
    if (!parent) {
      parent = {
        id, jira_key: stage.parent, title: stage.parent_title, quarter_label: row.quarter_label,
        project_priorities: ranks ?? {},
        project_included: context?.project_included,
        people_source_key: context?.people_source_key,
        subgroup_id: approved ? undefined : context?.subgroup_id,
        subgroup_ids: approved ? [] : context?.subgroup_ids,
        subgroup_hours: approved ? undefined : context?.subgroup_hours,
        assignee_display_name: context?.assignee_display_name,
        developer_display_name: context?.developer_display_name,
        customer: context?.customer,
        priority: ranks && Object.keys(ranks).length === 1 ? Object.values(ranks)[0] : null,
        children: [], estimate_hours: 0, included_in_planning: true,
      } as unknown as Row;
      groups.set(id, parent);
      result.push(parent);
    }
    if (approved || context?.subgroup_ids == null) {
      // Прежние планы утверждали этапы отдельно. Собираем их группы без повторения проекта.
      parent.subgroup_ids = [...new Set([...projectGroupIds(parent), ...projectGroupIds(row)])];
    }
    if (row.approved_scenarios?.length) {
      const plans = new Map((parent.approved_scenarios ?? []).map(plan => [plan.id, plan]));
      for (const plan of row.approved_scenarios) plans.set(plan.id, plan);
      parent.approved_scenarios = [...plans.values()];
    }
    (parent.children as unknown as Row[]).push({...row, has_parent_in_backlog: true, parent_context: null});
    let total = 0;
    for (const field of ['estimate_analyst_hours','estimate_dev_hours','estimate_qa_hours','estimate_opo_hours'] as const) {
      const hours = row[field] ?? 0;
      parent[field] = (parent[field] ?? 0) + hours;
      total += hours;
    }
    parent.estimate_hours = (parent.estimate_hours ?? 0) + (row.estimate_hours ?? total);
  }
  return result;
}

export function projectColumns(columns: TableColumnType<Row>[]): TableColumnType<Row>[] {
  return columns.map(column => ({
    ...column,
    render(value, row, i) {
      // Текущие этапы — справка. Этапы, отдельно утверждённые в старых планах, сохраняют часы и действия.
      if (row.referenceStage &&
        column.dataIndex !== 'title' && column.dataIndex !== 'jira_status' &&
        !['stage', 'assignee', 'developer', 'customer', 'subgroup'].includes(String(column.key))) return null;
      if (row.id.startsWith('project:')) {
        if (column.dataIndex !== 'title' && column.dataIndex !== 'priority' &&
          !['assignee', 'developer', 'customer', 'subgroup', 'roles', 'total_hours', 'in_plan', 'scenario'].includes(String(column.key))) return null;
      }
      return column.render ? column.render(value, row, i) : value;
    },
  }));
}
