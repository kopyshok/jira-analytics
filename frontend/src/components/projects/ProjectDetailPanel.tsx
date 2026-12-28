import React from 'react';
import { Card, Spin, Table } from 'antd';
import { useSearchParams } from 'react-router';
import { useProjectDetail } from '../../hooks/useProjects';
import { useProjectSummary } from '../../hooks/useProjectSummary';
import { ProjectQuarters } from '../QuarterHours';
import { ProjectHeader } from './ProjectHeader';
import { ProjectAnalysisView } from './ProjectAnalysisView';
import { ProjectPresentationView } from './ProjectPresentationView';
import { ProjectPlanView } from './ProjectPlanView';
import { DARK_THEME } from '../../utils/constants';

type ViewMode = 'analysis' | 'presentation' | 'plan';

interface Props {
  projectKey: string;
  year: number;
  quarter: number;
}

export const ProjectDetailPanel: React.FC<Props> = ({ projectKey, year, quarter }) => {
  const [searchParams, setSearchParams] = useSearchParams();
  const view = (searchParams.get('view') as ViewMode) ?? 'analysis';

  const { data: detail, isLoading: detailLoading, error: detailError } = useProjectDetail(projectKey);
  const { data: summary, isLoading: summaryLoading } = useProjectSummary(projectKey);

  const stages = detail?.stages ?? [];
  const periods = [...new Set(stages.flatMap(s => Object.keys(s.quarters)))].sort();
  const handleViewChange = (v: ViewMode) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev);
      next.set('view', v);
      return next;
    });
  };

  if (detailLoading) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Spin size="large" />
      </div>
    );
  }

  if (detailError || !detail) {
    return (
      <div style={{ flex: 1, padding: 32, color: DARK_THEME.textMuted }}>
        Проект не найден. Проверьте ключ и выбранную команду.
      </div>
    );
  }

  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <ProjectHeader
        detail={detail}
        summary={summary}
        view={view}
        onViewChange={handleViewChange}
      />
      <div style={{ flex: 1, overflowY: 'auto' }}>
        {view === 'analysis' && <ProjectQuarters projectKey={projectKey} />}
        {view === 'analysis' && stages.length > 0 && (
          <Card size="small" title="Этапы проекта · фактические часы" style={{ margin: 12 }}>
            <Table size="small" pagination={false} scroll={{ x: 'max-content' }} rowKey="key" dataSource={stages}
              columns={[
                { title: 'Этап', render: (_, r) => (r.kind === 'delivery' ? 'Delivery' : 'Discovery') + ' · ' + r.key },
                ...periods.map(q => ({ title: q, dataIndex: ['quarters', q], render: (v?: number) => v?.toLocaleString('ru') ?? '—' })),
                { title: 'Исследования за всё время', render: (_, r) => r.separate ? r.separate+' ч отдельно' : r.included ? r.included+' ч в составе проекта' : '—' },
                { title: 'Проект за всё время', render: (_, r) => Object.values(r.quarters).reduce((a, b) => a + b, 0).toLocaleString('ru') },
                ...(stages.some(s => s.mgmt) ? [{ title: 'Управление, вне факта', render: (_: unknown, r: typeof stages[number]) => r.mgmt ? r.mgmt.toLocaleString('ru') + ' ч' : '—' }] : []),
              ]} />
          </Card>
        )}
        {view === 'analysis' && (
          <ProjectAnalysisView
            detail={detail}
            summary={summaryLoading ? undefined : summary}
          />
        )}
        {view === 'presentation' && (
          <ProjectPresentationView
            detail={detail}
            summary={summaryLoading ? undefined : summary}
          />
        )}
        {view === 'plan' && (
          <ProjectPlanView projectKey={projectKey} year={year} quarter={quarter} />
        )}
      </div>
    </div>
  );
};
