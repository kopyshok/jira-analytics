import { useEffect } from 'react';
import { App, Modal, Form, Input, InputNumber, Select } from 'antd';
import { useCreateBacklogItem, useUpdateBacklogItem, useProjects } from '../../hooks/useBacklog';
import { useTeams } from '../../hooks/useSync';
import { useGlobalTeamFilter } from '../../hooks/useGlobalTeamFilter';
import type { BacklogItemResponse, BacklogImpactRisk } from '../../types/api';
import { useOpoCutoff } from '../../hooks/useOpoCutoff';

interface Props {
  open: boolean;
  item?: BacklogItemResponse | null;
  onClose: () => void;
}

interface FormValues {
  title: string;
  project_id?: string;
  team?: string;
  priority?: number;
  estimate_analyst_hours?: number;
  estimate_dev_hours?: number;
  estimate_qa_hours?: number;
  estimate_opo_hours?: number;
  opo_analyst_ratio?: number;
  impact?: BacklogImpactRisk;
  risk?: BacklogImpactRisk;
  parallel_count_analyst?: number;
  parallel_count_dev?: number;
}

const IMPACT_RISK_OPTIONS = [
  { value: 'low', label: 'Низкий' },
  { value: 'medium', label: 'Средний' },
  { value: 'high', label: 'Высокий' },
];

export default function BacklogManualModal({ open, item, onClose }: Props) {
  const { opoOffNow } = useOpoCutoff();
  const { notification } = App.useApp();
  const { data: projects } = useProjects();
  const { data: teams } = useTeams();
  const { selectedTeams } = useGlobalTeamFilter();
  const create = useCreateBacklogItem();
  const update = useUpdateBacklogItem();
  const [form] = Form.useForm<FormValues>();

  const isEdit = !!item;
  // Поле команды нужно только ручным идеям. У привязанных к Jira элементов
  // команда приходит из задачи — менять её здесь нельзя.
  const isLinked = !!item?.issue_id;

  useEffect(() => {
    if (!open) return;
    if (item) {
      form.setFieldsValue({
        title: item.title,
        project_id: item.project_id ?? undefined,
        team: item.team ?? undefined,
        priority: item.priority ?? undefined,
        estimate_analyst_hours: item.estimate_analyst_hours ?? undefined,
        estimate_dev_hours: item.estimate_dev_hours ?? undefined,
        estimate_qa_hours: item.estimate_qa_hours ?? undefined,
        estimate_opo_hours: item.estimate_opo_hours ?? undefined,
        opo_analyst_ratio: item.opo_analyst_ratio ?? 0.5,
        impact: item.impact ?? undefined,
        risk: item.risk ?? undefined,
        parallel_count_analyst: item.parallel_count_analyst ?? undefined,
        parallel_count_dev: item.parallel_count_dev ?? undefined,
      });
    } else {
      form.resetFields();
      form.setFieldsValue({
        opo_analyst_ratio: 0.5,
        // Предзаполняем командой из активного фильтра, чтобы новая идея сразу
        // попадала в текущий вид. Если выбрано несколько — берём первую.
        team: selectedTeams.length > 0 ? selectedTeams[0] : undefined,
      });
    }
  }, [open, item, form, selectedTeams]);

  const handleSubmit = (values: FormValues) => {
    const payload = {
      ...values,
      priority: item?.project_priorities ? undefined : values.priority,
      // empty-string → undefined for optional fields
      project_id: values.project_id || undefined,
      impact: values.impact || undefined,
      risk: values.risk || undefined,
      // У привязанных к Jira элементов команду не трогаем — она из задачи.
      team: isLinked ? undefined : (values.team || undefined),
    };
    if (isEdit && item) {
      update.mutate(
        { id: item.id, data: payload },
        {
          onSuccess: () => {
            notification.success({ title: 'Обновлено' });
            onClose();
          },
          onError: (e) =>
            notification.error({ title: 'Ошибка', description: (e as Error).message }),
        },
      );
    } else {
      create.mutate(payload, {
        onSuccess: () => {
          notification.success({ title: 'Создано' });
          onClose();
        },
        onError: (e) =>
          notification.error({ title: 'Ошибка', description: (e as Error).message }),
      });
    }
  };

  return (
    <Modal
      title={isEdit ? 'Редактирование идеи' : 'Новая идея'}
      open={open}
      onCancel={onClose}
      onOk={() => form.submit()}
      confirmLoading={create.isPending || update.isPending}
      destroyOnHidden
      width={560}
    >
      <Form form={form} layout="vertical" onFinish={handleSubmit}>
        <Form.Item name="title" label="Название" rules={[{ required: true, message: 'Укажите название' }]}>
          <Input placeholder="Например: Миграция на новую версию API" />
        </Form.Item>

        <Form.Item name="project_id" label="Проект">
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="Выберите проект"
            options={projects?.map((p) => ({ value: p.id, label: `${p.key} — ${p.name}` }))}
          />
        </Form.Item>

        {!isLinked && (
          <Form.Item
            name="team"
            label="Команда"
            tooltip="Идея появится в списке у тех, у кого выбрана эта команда. Без команды — только в общем списке «Все команды»."
          >
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="Выберите команду"
              options={(teams ?? []).map((t) => ({ value: t, label: t }))}
            />
          </Form.Item>
        )}

        {item?.project_priorities ? <p>Оценка команды редактируется в строке проекта в бэклоге.</p> :
        <Form.Item label="Оценка по ролям (часы)" style={{ marginBottom: 0 }}>
          <div style={{ display: 'grid', gridTemplateColumns: opoOffNow ? '1fr 1fr 1fr' : '1fr 1fr 1fr 1fr', gap: 12 }}>
            <Form.Item name="estimate_analyst_hours" label="АН ч">
              <InputNumber min={0} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="estimate_dev_hours" label="ПР ч">
              <InputNumber min={0} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="estimate_qa_hours" label="ТС ч">
              <InputNumber min={0} style={{ width: '100%' }} />
            </Form.Item>
            {!opoOffNow && (
              <Form.Item name="estimate_opo_hours" label="ОПЭ ч">
                <InputNumber min={0} style={{ width: '100%' }} />
              </Form.Item>
            )}
          </div>
        </Form.Item>}

        {!opoOffNow && (
          <Form.Item
            name="opo_analyst_ratio"
            label="Доля ОПЭ на аналитика (0…1)"
            tooltip="Какая часть часов ОПЭ ложится на АН; остальное — на ПР"
          >
            <InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} />
          </Form.Item>
        )}

        <Form.Item
          label="Параллельность (чел. по ролям)"
          tooltip="Сколько человек работают на фазе одновременно — сокращает календарный срок. Пусто = брать из настроек проекта (по умолчанию 1)."
          style={{ marginBottom: 0 }}
        >
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <Form.Item name="parallel_count_analyst" label="АН">
              <InputNumber min={1} max={5} precision={0} placeholder="из проекта" style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item name="parallel_count_dev" label="ПР">
              <InputNumber min={1} max={5} precision={0} placeholder="из проекта" style={{ width: '100%' }} />
            </Form.Item>
          </div>
        </Form.Item>

        <Form.Item label="Приоритизация" style={{ marginBottom: 0 }}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
            {item?.project_priorities ? <Form.Item label="Приоритет проекта">{item.priority ?? '—'}</Form.Item> :
            <Form.Item name="priority" label="Приоритет">
              <InputNumber min={1} style={{ width: '100%' }} />
            </Form.Item>}
            <Form.Item name="impact" label="Impact">
              <Select allowClear options={IMPACT_RISK_OPTIONS} />
            </Form.Item>
            <Form.Item name="risk" label="Risk">
              <Select allowClear options={IMPACT_RISK_OPTIONS} />
            </Form.Item>
          </div>
        </Form.Item>
      </Form>
    </Modal>
  );
}
