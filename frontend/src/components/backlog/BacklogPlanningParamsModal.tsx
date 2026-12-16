import { useMemo, useState } from 'react';
import { Alert, App, Button, Col, Divider, InputNumber, Modal, Row, Space, Tag, Typography } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { useUpdateBacklogItem } from '../../hooks/useBacklog';
import { useHoursBreakdown } from '../../hooks/useHoursBreakdown';
import { useGlobalPeriod } from '../../hooks/useGlobalPeriod';
import { api } from '../../api/client';
import HoursBreakdownTable from '../hours/HoursBreakdownTable';
import PlanConflictBanner from '../hours/PlanConflictBanner';
import PlanEditDrawer from '../hours/PlanEditDrawer';
import type { BacklogItemResponse } from '../../types/api';

interface Props {
  item: BacklogItemResponse;
  isProject: boolean;
  isStage: boolean;
  readOnly: boolean;
  onClose: () => void;
}

// В расчёте календаря тестирование и ОПЭ используют часы и вовлечённость.
const phases = { analyst: 'Анализ', dev: 'Разработка' };
type Phase = keyof typeof phases;
type Parameter = `duration_${Phase}_days` | `parallel_count_${Phase}`;

export default function BacklogPlanningParamsModal({ item, isProject, isStage, readOnly, onClose }: Props) {
  const { notification } = App.useApp();
  const update = useUpdateBacklogItem();
  const [changes, setChanges] = useState<Partial<Record<Parameter, number | null>>>({});
  const [editPlanOpen, setEditPlanOpen] = useState(false);
  const { period } = useGlobalPeriod();
  const issueId = item.issue_id;
  const teams = Object.keys(item.project_priorities ?? {});
  const team = teams.length === 1 ? teams[0] : undefined;

  // Вложенные строки не содержат параметров фаз, а в проекте могут быть часы команды.
  const { data: freshItem, isLoading, isError } = useQuery({
    queryKey: ['backlog', 'item', item.id, team, period.year, period.quarter],
    queryFn: () => api.get<BacklogItemResponse>(`/backlog/${item.id}`, {
      team, year: String(period.year), quarter: String(period.quarter),
    }),
  });
  const planSrc = freshItem ?? item;
  // Стабильные объекты: драуэр переписывает форму при смене значений, и новый
  // литерал на каждой перерисовке стирал бы несохранённый ввод.
  const planJira = useMemo(() => ({
    analyst: planSrc.estimate_analyst_hours_jira ?? null,
    dev: planSrc.estimate_dev_hours_jira ?? null,
    qa: planSrc.estimate_qa_hours_jira ?? null,
    opo: planSrc.estimate_opo_hours_jira ?? null,
  }), [planSrc]);
  const planEffective = useMemo(() => ({
    analyst: planSrc.estimate_analyst_hours ?? null,
    dev: planSrc.estimate_dev_hours ?? null,
    qa: planSrc.estimate_qa_hours ?? null,
    opo: planSrc.estimate_opo_hours ?? null,
  }), [planSrc]);

  const { data: hoursData, isLoading: hoursLoading } = useHoursBreakdown(
    issueId,
    period.year,
    period.quarter,
  );

  const setField = (key: Parameter, value: number | null) =>
    setChanges(previous => ({ ...previous, [key]: value }));

  const handleSave = () => {
    if (!freshItem || readOnly || isStage) return;
    const patch = Object.fromEntries(
      (Object.keys(changes) as Parameter[]).filter(key => changes[key] !== freshItem[key])
        .map(key => [key, changes[key]]),
    );
    if (Object.keys(patch).length === 0) {
      onClose();
      return;
    }
    update.mutate(
      { id: item.id, data: patch },
      {
        onSuccess: () => {
          notification.success({ title: 'Параметры сохранены' });
          onClose();
        },
        onError: (e) => notification.error({ title: 'Не удалось сохранить', description: (e as Error).message || undefined }),
      },
    );
  };

  const phaseFields = (phase: Phase) => {
    const durationKey = `duration_${phase}_days` as const;
    const parallelKey = `parallel_count_${phase}` as const;
    const duration = durationKey in changes ? changes[durationKey] : freshItem?.[durationKey];
    const parallel = parallelKey in changes ? changes[parallelKey] : freshItem?.[parallelKey];
    const jira = freshItem?.[`duration_${phase}_days_jira`];
    return (
      <Col key={phase} xs={24} md={12}>
        <Typography.Title level={5} style={{ marginTop: 0 }}>{phases[phase]}</Typography.Title>
        <Space orientation="vertical" size={8}>
          <Space wrap>
            <span style={{ width: 150 }}>Длительность, дней</span>
            <InputNumber aria-label={phases[phase] + ', дней'} disabled={readOnly}
              value={duration} onChange={v => setField(durationKey, v)}
              min={0} step={1} placeholder="Авто" style={{ width: 120 }} />
            {duration != null && <Tag color={duration === jira ? 'cyan' : 'gold'}>
              {duration === jira ? 'Jira' : 'Вручную'}
            </Tag>}
            {!readOnly && jira != null && duration !== jira && (
              <Button size="small" icon={<ReloadOutlined />} onClick={() => setField(durationKey, jira)}>
                К Jira
              </Button>
            )}
          </Space>
          <Space wrap>
            <span style={{ width: 150 }}>Параллельность</span>
            <InputNumber aria-label={phases[phase] + ', параллельность'} disabled={readOnly}
              value={parallel} onChange={v => setField(parallelKey, v)}
              precision={0} min={1} max={5} placeholder="Из проекта" style={{ width: 120 }} />
          </Space>
        </Space>
      </Col>
    );
  };

  return (
    <>
      <Modal
        open
        onCancel={onClose}
        onOk={handleSave}
        okText="Сохранить"
        cancelText="Отмена"
        footer={readOnly || isStage ? <Button onClick={onClose}>Закрыть</Button> : undefined}
        okButtonProps={{ disabled: !freshItem }}
        confirmLoading={update.isPending}
        title={`Параметры планирования — ${item.jira_key ?? ''} ${item.title}`}
        width={900}
        loading={isLoading}
      >
        {isError && <Alert type="error" title="Не удалось загрузить параметры задачи" />}
        {isProject && (
          <Typography.Paragraph>
            Параметры проекта общие для всех команд. {readOnly
              ? `Менять их может команда-владелец${item.team ? ' «' + item.team + '»' : ''}.`
              : 'На подбор команды влияет переключатель «В план» в бэклоге.'}
          </Typography.Paragraph>
        )}
        {isStage ? (
          <Typography.Paragraph>
            В сценарий входит весь проект. Длительность и параллельность задаются в его строке в бэклоге.
          </Typography.Paragraph>
        ) : freshItem && (
          <>
            <Typography.Paragraph type="secondary">
              При расчёте ресурсного плана пустая длительность или ноль означают автоматический расчёт.
              Пустая параллельность берётся из настроек проекта, по умолчанию 1.
              {issueId && ' Если длительность заполнена в Jira, синхронизация заменит ручное значение.'}
            </Typography.Paragraph>
            <Row gutter={[24, 16]}>{phaseFields('analyst')}{phaseFields('dev')}</Row>
          </>
        )}

        {issueId && (
          <>
            <Divider style={{ margin: '20px 0 12px' }} />
            <Typography.Title level={4} style={{ marginTop: 0, marginBottom: 12 }}>
              {isStage ? 'Часы этапа' : isProject ? 'Часы проекта по всем командам' : 'Часы задачи'}
            </Typography.Title>
            {(isProject || isStage) && (
              <Typography.Paragraph type="secondary">
                Здесь показаны исходные часы. Для оценки работы своей команды на квартал нажмите «Оценки» под названием проекта в бэклоге.
              </Typography.Paragraph>
            )}
            {!readOnly && <PlanConflictBanner issueId={issueId} />}
            {hoursData && <HoursBreakdownTable data={hoursData} loading={hoursLoading} />}
            {!readOnly && (
              <Button style={{ marginTop: 12 }} disabled={!freshItem} onClick={() => setEditPlanOpen(true)}>
                Редактировать исходные часы
              </Button>
            )}
          </>
        )}
      </Modal>

      {issueId && !readOnly && (
        <PlanEditDrawer
          open={editPlanOpen}
          onClose={() => setEditPlanOpen(false)}
          issueId={issueId}
          issueKey={item.jira_key ?? item.title}
          jiraValues={planJira}
          effectiveValues={planEffective}
        />
      )}
    </>
  );
}
