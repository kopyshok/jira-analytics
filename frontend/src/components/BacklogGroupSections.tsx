import { useState, type ReactNode } from 'react';
import { RightOutlined } from '@ant-design/icons';
import { addHours, format, total } from '../hooks/useQuarterHours';
import { foldOpo } from '../utils/opo';
import { rowHours, sectionId, SHARED, type GroupOption } from '../utils/projectGroups';
import type { BacklogItemResponse as Row, ResourceSummaryOut } from '../types/api';

type Props = {
  rows: Row[] | undefined;
  options: GroupOption[];
  available?: ResourceSummaryOut['available_by_subgroup_role'];
  opoOff: boolean;
  children: (rows: Row[] | undefined) => ReactNode;
};

/** У проекта одно место в списке, часы этапов уже входят в итог родителя. */
export default function BacklogGroupSections({ rows, options, available, opoOff, children }: Props) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  if (!options.length || !rows?.length) return children(rows);
  const sections = new Map<string, Row[]>();
  const labels = new Map(options.map(g => [g.value, g.label]));
  for (const row of rows) {
    const key = sectionId(row);
    if (key && key !== SHARED && !labels.has(key)) labels.set(key, 'Группа удалена');
    if (!sections.has(key)) sections.set(key, []);
    sections.get(key)!.push(row);
  }
  labels.set(SHARED, 'Общие проекты');
  labels.set('', 'Без группы');

  return Array.from(labels, ([key, label]) => {
    const items = sections.get(key);
    if (!items) return null;
    const open = !collapsed.has(key);
    const sum = addHours(items.map(row => opoOff ? foldOpo(rowHours(row), row.opo_analyst_ratio) : rowHours(row)));
    const hours = items.reduce((all, row) => all + (row.estimate_hours ?? total(rowHours(row))), 0);
    const capacity = available?.[key];
    return <section key={key} className="backlog-group">
      <button type="button" className="backlog-group-title" aria-expanded={open}
        onClick={() => setCollapsed(previous => {
          const next = new Set(previous);
          if (open) next.add(key);
          else next.delete(key);
          return next;
        })}>
        <RightOutlined rotate={open ? 90 : 0} />
        <strong>{label} · {items.length}</strong>
        <span>АН {format(sum.analyst)} · ПР {format(sum.dev)} · ТС {format(sum.qa)}
          {!opoOff && ' · ОПЭ ' + format(sum.opo)}</span>
        <strong>{format(hours)} ч</strong>
        {capacity && <span>Доступно {format(Object.values(capacity).reduce((a, b) => a + b, 0))} ч</span>}
      </button>
      {open && children(items)}
    </section>;
  });
}
