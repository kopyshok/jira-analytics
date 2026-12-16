import { useState } from 'react';
import { Alert, App, Button, Drawer, Empty, Input, Modal, Radio, Select, Space, Table, Tag, Typography } from 'antd';
import { ApartmentOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { labels, other, stageWarning, useProjectStages } from '../hooks/useProjectStages';
import type { Kind, Stage } from '../hooks/useProjectStages';

function currentQuarter() {
  const d = new Date();
  return d.getFullYear() + '-Q' + (Math.floor(d.getMonth() / 3) + 1);
}

function EditStage({ row, team, siblings, close }: {
  row: Stage; team: string; siblings: Stage[]; close: () => void;
}) {
  const qc = useQueryClient();
  const { message } = App.useApp();
  const [kind, setKind] = useState<Kind | undefined>(row.kind ?? undefined);
  const [mode, setMode] = useState(row.standalone ? 'alone' : row.peer ? 'pair' : 'wait');
  const [peer, setPeer] = useState(row.peer);
  const [expected, setExpected] = useState(row.expected);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const opposite = other(kind ?? 'delivery');
  const pair = mode === 'pair';
  const options = siblings.filter(s => s.key !== row.key && (s.peer === row.key ||
    (!s.standalone && !s.peer && s.kind !== kind)))
    .sort((a, b) => Number(row.jira_links.includes(b.key)) - Number(row.jira_links.includes(a.key)));
  const target = pair ? options.find(s => s.key === peer) : undefined;
  const year = new Date().getFullYear();
  const quarters = Array.from({ length: 20 }, (_, i) => ({ value: (year - 1 + Math.floor(i / 4)) + '-Q' + (i % 4 + 1) }));

  async function save() {
    setSaving(true);
    setError('');
    try {
      await api.put('/backlog/stages/' + encodeURIComponent(row.key), {
        team, kind, version: row.version, peer: target?.key, peer_version: target?.version,
        standalone: mode === 'alone',
        expected: mode === 'wait' ? expected : null,
      });
      for (const key of ['backlog', 'planning', 'projects', 'project-detail', 'project-plan',
        'projects-portfolio', 'issues', 'analytics', 'dashboard-projects', 'dashboard-norm-work']) {
        void qc.invalidateQueries({ queryKey: [key] });
      }
      message.success('Этапы сохранены');
      close();
    } catch (e) {
      setError((e as Error).message);
      void qc.invalidateQueries({ queryKey: ['backlog', 'stages', team] });
    } finally { setSaving(false); }
  }

  return <Modal open width={640} title={'Этап проекта · ' + row.key} onCancel={close} closable={!saving}
    mask={{ closable: false }} keyboard={!saving} cancelButtonProps={{ disabled: saving }} cancelText="Отмена"
    okText="Сохранить" confirmLoading={saving} onOk={save} okButtonProps={{ disabled: !kind || (pair && !target) }}>
    <Space orientation="vertical" size={16} style={{ width: '100%' }}>
      <div><Typography.Text type="secondary">{team} · {row.parent}</Typography.Text><br />{row.title}</div>
      <Radio.Group optionType="button" value={kind} onChange={e => {
        setKind(e.target.value); setPeer(null); setMode('wait'); setExpected(null);
      }} options={Object.entries(labels).map(([value, label]) => ({ value, label }))} />
      {kind && <>
        <Radio.Group value={mode} onChange={e => setMode(e.target.value)}>
          <Space orientation="vertical">
            <Radio value="pair">Связать с эпиком {opposite}</Radio>
            <Radio value="wait">Ожидаем {opposite}</Radio>
            <Radio value="alone">{kind === 'discovery' ? 'Реализация не требуется' : 'Отдельный Discovery не требуется'}</Radio>
          </Space>
        </Radio.Group>
        {pair && <Select style={{ width: '100%' }} placeholder="Выберите второй эпик команды" value={peer}
          showSearch={{ optionFilterProp: 'label' }} onChange={setPeer}
          notFoundContent="Нет свободного эпика этой команды под той же инициативой"
          options={options.map(s => ({ value: s.key, label: [
            s.key, row.jira_links.includes(s.key) ? 'Связь Jira' : '', s.hours + ' ч', s.plans.join(', '), s.title,
          ].filter(Boolean).join(' · ') }))} />}
        {mode === 'wait' && <Select allowClear style={{ width: '100%' }} options={quarters} value={expected}
          placeholder="Квартал напоминания · по умолчанию сейчас" onChange={v => setExpected(v ?? null)} />}
      </>}
      {kind && <Alert showIcon type="info" title={target ? row.key + ' · ' + labels[kind] + ' ↔ ' + target.key + ' · ' + opposite : 'Этап учитывается в проектной работе'}
        description={
          'Эпик — этап проекта: в сценарии отмечается проект целиком, его часы — оценка команды на квартал. Преданализ учитывается по настройкам команды. Утверждённые планы и Jira не изменятся.'} />}
      {row.peer && target?.key !== row.peer && <Alert type="warning" title={'Связь с ' + row.peer + ' будет снята. Сам эпик останется в проектной работе.'} />}
      {error && <Alert type="error" title={error} />}
    </Space>
  </Modal>;
}

type Manager = ReturnType<typeof useProjectStages>;

export function StageManager({ team, teams, data, onTeam, onEdit }: {
  team: string; teams: string[]; data: Manager; onTeam: (t: string) => void; onEdit: (row: Stage) => void;
}) {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState('all');
  const [search, setSearch] = useState('');
  const text = search.trim().toLowerCase();
  const warning = (r: Stage) => stageWarning(r, data.groups.get(r.parent) ?? [], currentQuarter());
  const rows = data.data?.items ?? [];
  const missing = data.data?.missing ?? [];
  const orphans = data.data?.orphans ?? [];
  const review = rows.filter(r => warning(r));
  const visible = (filter === 'review' ? review : rows).filter(r =>
    [r.key, r.title, r.parent, r.parent_title, r.peer].join(' ').toLowerCase().includes(text));
  return <>
    <Button icon={<ApartmentOutlined />} onClick={() => setOpen(true)}>Этапы проекта{review.length ? ' · ' + review.length : ''}</Button>
    <Drawer open={open} onClose={() => setOpen(false)} title="Этапы проекта" size="large">
      <Space orientation="vertical" size={14} style={{ width: '100%' }}>
        <Select style={{ width: '100%' }} placeholder="Выберите команду" showSearch value={team || undefined}
          options={teams.map(value => ({ value }))} onChange={onTeam} />
        {team && <>
          <Typography.Text type="secondary">Здесь только эпики выбранной команды. Связь задаётся один раз и действует во всех кварталах.</Typography.Text>
          <Input.Search allowClear placeholder="Ключ или название эпика, инициативы" value={search} onChange={e => setSearch(e.target.value)} />
          <Radio.Group optionType="button" value={filter} onChange={e => setFilter(e.target.value)} options={[
            { value: 'all', label: 'Эпики · ' + rows.length },
            { value: 'review', label: 'Проверить · ' + review.length },
            { value: 'missing', label: 'Нет эпика · ' + missing.length },
            { value: 'orphans', label: 'Без инициативы · ' + orphans.length },
          ]} />
          {data.isError && <Alert type="error" title={data.error.message} />}
          {filter === 'orphans' ? <>
            <Alert type="warning" title="Эпик в «Проектах» без инициативы в план не попадёт. Укажите инициативу в Jira или смените категорию, например на «Минорные изменения»" />
            <Table rowKey="key" size="small" dataSource={orphans.filter(m => (m.key + ' ' + m.title).toLowerCase().includes(text))}
              columns={[{ title: 'Эпик', dataIndex: 'key' }, { title: 'Название', dataIndex: 'title' }]} />
          </> : filter === 'missing' ? <>
            <Alert type="info" title="Команда указана в инициативе, но своего эпика ещё нет. Без эпика проект не попадёт в план" />
            <Table rowKey="key" size="small" loading={data.isLoading}
              dataSource={missing.filter(m => (m.key + ' ' + m.title).toLowerCase().includes(text))}
              columns={[{ title: 'Инициатива', dataIndex: 'key' }, { title: 'Название', dataIndex: 'title' }]} />
          </> : <Table<Stage> rowKey="key" size="small" loading={data.isLoading} dataSource={visible}
            locale={{ emptyText: <Empty description="Нет подходящих эпиков" /> }}
            pagination={{ pageSize: 10, showSizeChanger: false }} columns={[
              { title: 'Инициатива / эпик', render: (_, r) => <>
                <Typography.Text type="secondary">{r.parent} · {r.parent_title}</Typography.Text><br />
                <b>{r.key}</b> {r.title}<br /><Typography.Text type="secondary">
                  Факт за всё время · {r.hours} ч {r.plans.join(', ')}
                </Typography.Text>
              </> },
              { title: 'Этап и связь', width: 245, render: (_, r) => <>
                <Button type="link" style={{ padding: 0 }} onClick={() => onEdit(r)}>{r.kind ? labels[r.kind] : 'Указать этап'}</Button>
                {r.peer && <Tag color="green">{r.peer}</Tag>}
                <div>{r.standalone ? 'Без второго этапа' : r.expected && 'Ожидание · ' + r.expected}</div>
                {warning(r) && <Typography.Text type="warning">{warning(r)}</Typography.Text>}
              </> },
            ]} />}
        </>}
      </Space>
    </Drawer>
  </>;
}

export function StageChecks({ team, year, quarter, allocations }: {
  team: string; year: number | null; quarter: string | null;
  allocations: { included: boolean; jira_key: string | null }[];
}) {
  const data = useProjectStages(team);
  const [row, edit] = useState<Stage | null>(null);
  const included = new Set(allocations.flatMap(a => a.included && a.jira_key ? [a.jira_key] : []));
  const available = new Set(allocations.map(a => a.jira_key));
  // В черновике отмечают проект. Ключи этапов нужны только для проверки их порядка.
  for (const stage of data.data?.items ?? []) {
    if (!stage.done && included.has(stage.parent)) included.add(stage.key);
  }
  const period = year && quarter ? year + '-' + quarter : currentQuarter();
  const checks = (data.data?.items ?? []).flatMap(s => {
    if (s.done || (!available.has(s.parent) && !available.has(s.key))) return [];
    if (!included.has(s.key) && !(s.expected && s.expected <= period)) return [];
    const message = stageWarning(s, data.groups.get(s.parent) ?? [], period, included);
    return message ? [{ s, message }] : [];
  });
  const orphans = (data.data?.orphans ?? []).filter(o => included.has(o.key));
  if (data.isError) return <Alert type="warning" title="Не удалось проверить этапы проекта" />;
  const count = checks.length + (orphans.length ? 1 : 0);
  if (!count && !row) return null;
  return <>
    <Alert showIcon type="warning" title={'Проверка этапов · ' + count}
      description={<>
        {orphans.length > 0 && <div>Эпики «Проектов» без инициативы не дадут утвердить сценарий: {orphans.map(o => o.key).join(', ')}. Укажите инициативу или смените категорию.</div>}
        {checks.length > 0 && <details><summary style={{ cursor: 'pointer' }}>Проверить связи перед утверждением</summary>
        {checks.map(({ s, message }) => <div key={s.key}>
          <Button type="link" onClick={() => edit(s)}>{s.key}</Button>{message}
        </div>)}</details>}</>} />
    {row && <StageEditor row={row} team={team} data={data} close={() => edit(null)} />}
  </>;
}

export function StageEditor({ row, team, data, close }: { row: Stage; team: string; data: Manager; close: () => void }) {
  return <EditStage row={row} team={team} siblings={data.groups.get(row.parent) ?? []} close={close} />;
}
