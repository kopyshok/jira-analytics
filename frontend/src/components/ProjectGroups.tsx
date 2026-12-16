import { useState } from 'react';
import { Alert, App, Button, Checkbox, Modal, Space, Typography } from 'antd';
import { DownOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { groupNames, type GroupOption } from '../utils/projectGroups';
import { format, total } from '../hooks/useQuarterHours';
import type { ProjectGroupFields } from '../types/api';

type Props = {
  projectKey: string;
  ids: string[];
  team: string;
  year: number;
  quarter: number;
  options: readonly GroupOption[];
  editable: boolean;
  hours?: ProjectGroupFields['subgroup_hours'];
};

function GroupDialog({ projectKey, ids, team, year, quarter, options, close }: Props & { close: () => void }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  // Исходный состав на момент открытия, даже если пришла правка другого сотрудника.
  const [previous] = useState(ids);
  const [selected, setSelected] = useState(ids);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const changed = previous.length !== selected.length || selected.some(id => !previous.includes(id));

  async function save() {
    setSaving(true);
    setError('');
    try {
      await api.put('/backlog/project-groups/' + encodeURIComponent(projectKey), {
        team, year, quarter, subgroup_ids: selected, previous,
      });
      for (const key of ['backlog', 'planning', 'projects', 'projects-portfolio', 'project-plan', 'gantt', 'dashboard-projects']) {
        void qc.invalidateQueries({ queryKey: [key] });
      }
      message.success('Группы проекта сохранены');
      close();
    } catch (e) {
      setError((e as Error).message);
      void qc.invalidateQueries({ queryKey: ['backlog'] });
      void qc.invalidateQueries({ queryKey: ['planning'] });
    } finally { setSaving(false); }
  }

  return <Modal open title={'Группы проекта · ' + projectKey} onOk={save} onCancel={close}
    okText="Сохранить" cancelText="Отмена" okButtonProps={{ disabled: !changed }} confirmLoading={saving}
    mask={{ closable: false }} closable={!saving} keyboard={!saving} cancelButtonProps={{ disabled: saving }}>
    <Space orientation="vertical" size={14} style={{ width: '100%' }}>
      <Typography.Text type="secondary">{team} · {year} · Q{quarter}</Typography.Text>
      <Checkbox.Group value={selected} onChange={setSelected} disabled={saving}
        style={{ display: 'flex', flexDirection: 'column', gap: 8 }} options={[...options]} />
      <div>
        <strong>{selected.length > 1 ? 'Общие проекты' : groupNames(selected, options) || 'Без группы'}</strong>
        <div>Выбор действует во всех черновиках команды на этот квартал. Утверждённые планы сохранятся.</div>
      </div>
      {changed && selected.length > 1 && <Alert type="warning" showIcon
        title="Общая оценка сохранится. Распределите часы между группами в «Оценках»." />}
      {error && <Alert type="error" title={error} />}
    </Space>
  </Modal>;
}

export function ProjectGroups(props: Props) {
  const [open, setOpen] = useState(false);
  const { projectKey, ids, options, editable, hours } = props;
  const label = hours
    ? ids.map(id => groupNames([id], options) + ' · ' + format(total(hours[id])) + ' ч').join(', ')
    : groupNames(ids, options) || 'Без группы';
  if (!editable) return <span style={{ overflowWrap: 'anywhere' }}>{label}</span>;
  return <>
    <Button size="small" type="text" aria-label={'Группы проекта ' + projectKey} title={label}
      style={{ height: 'auto', maxWidth: '100%', whiteSpace: 'normal', textAlign: 'left', fontSize: 12 }}
      onClick={e => { e.stopPropagation(); setOpen(true); }}>
      <span style={{ overflowWrap: 'anywhere' }}>{label}</span><DownOutlined style={{ fontSize: 9 }} />
    </Button>
    {open && <GroupDialog {...props} close={() => setOpen(false)} />}
  </>;
}
