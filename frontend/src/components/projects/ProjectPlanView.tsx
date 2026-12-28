import React from 'react';
import { Card, Spin, Table, Tag } from 'antd';
import { useProjectPlan } from '../../hooks/useProjects';
import { WorkTypeRings } from './plan/WorkTypeRings';
import { PhaseTimeline } from './plan/PhaseTimeline';
import { ProjectTasksTable } from './plan/ProjectTasksTable';
import { DARK_THEME } from '../../utils/constants';

const cardStyle = {
  background: DARK_THEME.cardBg,
  border: '1px solid var(--hairline, rgba(255,255,255,0.06))',
};

const cardTitle = (text: string) => (
  <span style={{ color: 'var(--text-2, #cfd8e5)', fontSize: 13 }}>{text}</span>
);

interface Props {
  projectKey: string;
  year: number;
  quarter: number;
}

export const ProjectPlanView: React.FC<Props> = ({ projectKey, year, quarter }) => {
  const { data, isLoading } = useProjectPlan(projectKey, year, quarter);

  if (isLoading || !data) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', padding: 48 }}>
        <Spin size="large" />
      </div>
    );
  }

  return (
    <div style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 16 }}>
      <WorkTypeRings
        workTypes={data.work_types}
        externalHours={data.external_hours}
        mgmtHours={data.mgmt_hours}
        totalPlan={data.total_plan}
        totalFact={data.total_fact}
        totalPct={data.total_pct}
      />

      {!!data.team_hours?.length && (
        <Card
          size="small"
          title={cardTitle(`Команды квартала · утверждено ${data.team_hours.filter(t => t.status === 'approved').reduce((s, t) => s + t.hours, 0).toLocaleString('ru')} ч`)}
          style={cardStyle}
          styles={{ header: { borderColor: 'var(--hairline, rgba(255,255,255,0.06))' }, body: { padding: 12 } }}
        >
          <Table
            size="small"
            pagination={false}
            rowKey="team"
            dataSource={data.team_hours}
            columns={[
              { title: 'Команда', dataIndex: 'team' },
              { title: 'Сценарий', render: (_, t) => (
                <>{t.scenario} <Tag color={t.status === 'approved' ? 'green' : 'default'}>{t.status === 'approved' ? 'утверждён' : 'черновик'}</Tag></>
              ) },
              { title: 'В сценарии', render: (_, t) => t.stages.map(k => k === data.key ? 'проект целиком' : k).join(', ') },
              { title: 'Часы', dataIndex: 'hours', align: 'right', render: (h: number) => h.toLocaleString('ru') },
            ]}
          />
        </Card>
      )}

      <Card
        size="small"
        title={cardTitle('Таймлайн проекта')}
        style={cardStyle}
        styles={{ header: { borderColor: 'var(--hairline, rgba(255,255,255,0.06))' }, body: { padding: 12 } }}
      >
        <PhaseTimeline timeline={data.timeline} mode="by-phase" />
      </Card>

      <Card
        size="small"
        title={cardTitle(`Задачи проекта · ${data.children.length}`)}
        style={cardStyle}
        styles={{ header: { borderColor: 'var(--hairline, rgba(255,255,255,0.06))' }, body: { padding: 12 } }}
      >
        <ProjectTasksTable children={data.children} />
      </Card>
    </div>
  );
};
