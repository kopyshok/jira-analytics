import { useState } from 'react';
import { Button, Empty, Modal, Table, Typography } from 'antd';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import { useGlobalTeamFilter } from '../../hooks/useGlobalTeamFilter';

interface Row {
  /** Проекта нет у эпика без инициативы; эпика нет у списания на самой инициативе. */
  project_key: string | null;
  project_summary: string | null;
  epic_key: string | null;
  epic_summary: string | null;
  team: string | null;
  employee: string;
  hours: number;
}

interface Report {
  enabled: boolean;
  total_hours: number;
  rows: Row[];
}

interface Props {
  /** Границы периода отчёта Аналитики, «2026-10-01». */
  periodStart: string;
  periodEnd: string;
  /** Команда, выбранная в отчёте, или 'all' — тогда команды из общего отбора. */
  selectedTeam: string;
}

const ddmmyyyy = (d: string) => `${d.slice(8, 10)}.${d.slice(5, 7)}.${d.slice(0, 4)}`;
const hours = (v: number) => v.toLocaleString('ru-RU', { maximumFractionDigits: 1 });
const byText = (a: string | null, b: string | null) => (a ?? '').localeCompare(b ?? '', 'ru');

/** Кнопка и окно отчёта «Часы управления»: что распределили на эпики за период. */
export default function MgmtHoursReport({ periodStart, periodEnd, selectedTeam }: Props) {
  const [open, setOpen] = useState(false);
  const { selectedTeams, selectedSubgroups } = useGlobalTeamFilter();
  const params = {
    start: periodStart,
    end: periodEnd,
    teams: selectedTeam !== 'all' ? selectedTeam : (selectedTeams.join(',') || undefined),
    subgroups: selectedSubgroups.join(',') || undefined,
  };
  const { data, isLoading } = useQuery({
    queryKey: ['analytics', 'mgmt-hours', params],
    queryFn: ({ signal }) => api.get<Report>('/analytics/mgmt-hours', params, signal),
    enabled: open,
  });

  const exportXlsx = () => {
    const p = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => { if (v) p.set(k, v); });
    window.location.href = `${import.meta.env.VITE_API_BASE_URL}/analytics/mgmt-hours/export.xlsx?${p.toString()}`;
  };

  const rows = data?.rows ?? [];

  return (
    <>
      <Button onClick={() => setOpen(true)}>Часы управления</Button>
      <Modal
        open={open}
        onCancel={() => setOpen(false)}
        footer={null}
        width={1040}
        title={`Часы управления на эпиках · ${ddmmyyyy(periodStart)} – ${ddmmyyyy(periodEnd)}`}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 12 }}>
          <Typography.Text type="secondary" style={{ flex: 1, fontSize: 12 }}>
            Управленческое время, распределённое списаниями на эпики и инициативы.
            В факт проектов и этапов не входит.
          </Typography.Text>
          <Typography.Text strong>Итого: {hours(data?.total_hours ?? 0)} ч</Typography.Text>
          <Button onClick={exportXlsx} disabled={!rows.length}>Экспорт XLSX</Button>
        </div>
        <Table<Row>
          size="small"
          loading={isLoading}
          rowKey={(r) => `${r.project_key}|${r.epic_key}|${r.employee}`}
          dataSource={rows}
          pagination={{ pageSize: 15, showSizeChanger: false, hideOnSinglePage: true }}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={data && !data.enabled
                  ? 'Правило не задано: Настройки → Планирование → «Часы управления на эпиках»'
                  : 'За период распределённых часов управления нет'}
              />
            ),
          }}
          columns={[
            {
              title: 'Проект',
              ellipsis: true,
              sorter: (a, b) => byText(a.project_key, b.project_key),
              render: (_, r) => (r.project_key ? <><b>{r.project_key}</b> {r.project_summary}</> : '—'),
            },
            {
              title: 'Эпик',
              ellipsis: true,
              sorter: (a, b) => byText(a.epic_key, b.epic_key),
              render: (_, r) => (r.epic_key ? <><b>{r.epic_key}</b> {r.epic_summary}</> : '—'),
            },
            {
              title: 'Команда эпика',
              dataIndex: 'team',
              width: 200,
              ellipsis: true,
              sorter: (a, b) => byText(a.team, b.team),
              render: (v: string | null) => v ?? '—',
            },
            {
              title: 'Сотрудник',
              dataIndex: 'employee',
              width: 190,
              ellipsis: true,
              sorter: (a, b) => byText(a.employee, b.employee),
            },
            {
              title: 'Часы',
              dataIndex: 'hours',
              width: 90,
              align: 'right',
              sorter: (a, b) => a.hours - b.hours,
              render: (v: number) => hours(v),
            },
          ]}
        />
      </Modal>
    </>
  );
}
