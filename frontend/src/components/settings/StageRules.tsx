import { useState } from 'react';
import { Alert, App, Button, Card, Input, Select, Space, Table, Typography } from 'antd';
import { SearchOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import { invalidateForEntity } from '../../hooks/useEventStream';

type Rules = { discovery: string; delivery: string; include_research: boolean };
type Row = Rules & { team: string };
const url = '/settings/stage-rules';
const queryKey = ['stage-rules'];
const normalize = (s: string) => s.toLowerCase().replaceAll('ё', 'е');
const masks = (s: string) => s.split(',').map(x => x.trim().toUpperCase());
const valid = (s: string) => !s.trim() || (masks(s).length <= 30 && masks(s).every(x => /^[A-Z0-9_*?-]{1,80}$/.test(x)));
const format = (s: string) => [...new Set(masks(s))].join(', ');

export default function StageRules() {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const { data = [], isLoading, isError } = useQuery({
    queryKey, queryFn: ({ signal }) => api.get<Row[]>(url, undefined, signal),
  });
  const [search, setSearch] = useState('');
  const [drafts, setDrafts] = useState(new Map<string, Rules>());
  const [saving, setSaving] = useState(new Set<string>());
  const terms = normalize(search).trim().split(/\s+/);
  const rows = data.filter(row => terms.every(word => normalize(row.team).includes(word)));
  function edit(row: Row, patch: Partial<Rules>) {
    setDrafts(prev => {
      const next = new Map(prev);
      const values = { ...row, ...prev.get(row.team), ...patch };
      if (values.discovery === row.discovery && values.delivery === row.delivery &&
          values.include_research === row.include_research) next.delete(row.team);
      else next.set(row.team, values);
      return next;
    });
  }
  async function save(team: string) {
    const draft = drafts.get(team);
    if (!draft || saving.has(team)) return;
    const values = { discovery: format(draft.discovery), delivery: format(draft.delivery), include_research: draft.include_research };
    setSaving(prev => new Set(prev).add(team));
    try {
      const result = await api.put<{matched:number; conflicts:number}>(url + '?team=' + encodeURIComponent(team), values);
      await qc.cancelQueries({ queryKey });
      qc.setQueryData<Row[]>(queryKey, old => old?.map(r => r.team === team ? {team, ...values} : r));
      setDrafts(prev => { const next = new Map(prev); next.delete(team); return next; });
      invalidateForEntity('issues', qc);
      invalidateForEntity('planning', qc);
      message.success(team + ' · По маскам найдено эпиков — ' + result.matched + '. Конфликтов — ' + result.conflicts);
    } catch (e) {
      message.error(e instanceof Error ? e.message : 'Правила не сохранены');
    } finally {
      setSaving(prev => { const next = new Set(prev); next.delete(team); return next; });
    }
  }
  function maskColumn(field: 'discovery' | 'delivery', title: string) {
    return { title, width: 142, render: (_: unknown, row: Row) => {
      const value = (drafts.get(row.team) ?? row)[field];
      return <>
        <Input aria-label={title + ' · ' + row.team} placeholder="Нет маски" value={value}
          disabled={saving.has(row.team)} status={valid(value) ? undefined : 'error'}
          onChange={e => edit(row, {[field]: e.target.value})} />
        {!valid(value) && <Typography.Text type="danger">Проверьте маску</Typography.Text>}
      </>;
    }};
  }
  return <Card title="Этапы проектов">
    <Space wrap style={{marginBottom:12}}>
      <Input allowClear prefix={<SearchOutlined />} placeholder="Поиск по названию команды"
        value={search} onChange={e => setSearch(e.target.value)} style={{width:310}} />
      <Typography.Text type="secondary">Команд · {rows.length} из {data.length}</Typography.Text>
      {!!drafts.size && <Typography.Text type="warning">Не сохранено · {drafts.size}</Typography.Text>}
    </Space>
    <Typography.Paragraph>Маски действуют только на эпики внутри проекта. Несколько масок разделяйте запятой. * заменяет любое число символов, ? — один.</Typography.Paragraph>
    <details style={{marginBottom:16}}>
      <summary style={{cursor:'pointer'}}>Как учитывается преданализ и применяются правила</summary>
      <p>«Отдельно» — 30 ч проекта и 10 ч исследований. «В проекте» — 40 ч проекта, из них 10 ч исследований.</p>
      Пустое поле отключает маску. Если подходят обе маски, выберите тип в «Категориях задач». Сохранение обновляет загруженные эпики команды и факт за все периоды. Ручной выбор и связи сохраняются.
    </details>
    {isError ? <Alert type="error" title="Не удалось загрузить правила команд" /> :
      <Table<Row> rowKey="team" size="small" loading={isLoading} dataSource={rows} pagination={false}
        scroll={{x:720, y:'max(300px, calc(100vh - 420px))'}} locale={{emptyText:search ? 'Команды не найдены' : 'В реестре нет команд'}}
        columns={[
          {title:'Команда', dataIndex:'team'},
          maskColumn('discovery','Discovery'), maskColumn('delivery','Delivery'),
          {title:'Преданализ', width:143, render: (_, row) =>
            <Select style={{width:'100%'}} aria-label={'Преданализ · ' + row.team} disabled={saving.has(row.team)}
              value={(drafts.get(row.team) ?? row).include_research ? 'project' : 'separate'}
              options={[{value:'separate',label:'Отдельно'},{value:'project',label:'В проекте'}]}
              onChange={value => edit(row,{include_research:value === 'project'})} />},
          {title:'Действие', width:122, render: (_, {team}) => {
            const draft = drafts.get(team);
            return <Button type={draft ? 'primary' : 'default'} loading={saving.has(team)}
              disabled={!draft || !valid(draft.discovery) || !valid(draft.delivery)} onClick={() => save(team)}>Сохранить</Button>;
          }},
        ]} />}
  </Card>;
}
