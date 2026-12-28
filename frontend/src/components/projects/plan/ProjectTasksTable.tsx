import React from 'react';
import { Empty, Table } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { PlanChild } from '../../../types/projects';
import { DARK_THEME } from '../../../utils/constants';

const mgmtColumn: ColumnsType<PlanChild>[number] = {
  title: <span title="Часы управления, распределённые на эпики. В факт проекта не входят">Управление</span>,
  dataIndex: 'mgmt_hours',
  width: 110,
  align: 'right',
  render: (hours?: number) => (hours ? `${Math.round(hours)} ч` : '—'),
};

const columns: ColumnsType<PlanChild> = [
  {
    title: 'Ключ',
    dataIndex: 'key',
    width: 110,
    render: (key: string, row) =>
      row.jira_url ? (
        <a href={row.jira_url} target="_blank" rel="noreferrer">{key}</a>
      ) : key,
  },
  {
    title: 'Название',
    dataIndex: 'title',
    // Название — единственная тянущаяся колонка, остальным заданы ширины.
    // Без minWidth в узкой панели она схлопывается в многоточие.
    ellipsis: true,
    render: (title: string | null) => title ?? '—',
  },
  {
    title: 'Статус',
    dataIndex: 'status',
    width: 120,
    ellipsis: true,
    render: (status: string | null) => status ?? '—',
  },
  {
    title: 'Часы',
    dataIndex: 'hours',
    width: 80,
    align: 'right',
    sorter: (a, b) => a.hours - b.hours,
    render: (hours: number) => `${Math.round(hours)} ч`,
  },
];

export const ProjectTasksTable: React.FC<{ children: PlanChild[] }> = ({ children }) => {
  if (children.length === 0) {
    return (
      <Empty
        description={<span style={{ color: DARK_THEME.textMuted }}>Нет задач</span>}
        image={Empty.PRESENTED_IMAGE_SIMPLE}
      />
    );
  }
  return (
    <Table
      rowKey="key"
      size="small"
      pagination={false}
      columns={children.some((c) => c.mgmt_hours) ? [...columns, mgmtColumn] : columns}
      dataSource={children}
    />
  );
};
