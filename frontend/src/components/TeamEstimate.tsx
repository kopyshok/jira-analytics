import { useState } from 'react';
import { Alert, App, Button, Checkbox, InputNumber, Modal, Select, Spin, Typography } from 'antd';
import { Link } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useGlobalPeriod } from '../hooks/useGlobalPeriod';
import { useScenarios } from '../hooks/usePlanning';
import { api } from '../api/client';
import type { BacklogItemResponse as Row } from '../types/api';
import { addHours, format, History, names, roles, total, useQuarterHours } from './QuarterHours';
import type { Hours, QuarterData } from './QuarterHours';

type Estimate = Partial<Hours> & { version?: string };
type Estimates = Record<string, Estimate>;
const short = { analyst: 'АН', dev: 'ПР', qa: 'ТС', opo: 'ОПЭ' };
const url = '/backlog/team-estimates';
const pick = (h: Estimate): Hours => ({
  analyst: h.analyst ?? 0, dev: h.dev ?? 0, qa: h.qa ?? 0, opo: h.opo ?? 0,
});

function Suggestions({ stages, onUse }: { stages: QuarterData['stages']; onUse: (h: Hours) => void }) {
  const [picked, setPicked] = useState<string[]>([]);
  const sums = addHours(stages.filter(s => picked.includes(s.key)).map(s => s.hours));
  if (!stages.length) return null;
  return <details className="qh-stages">
    <summary>Подсказка по открытым эпикам · {stages.length}</summary>
    <div style={{ maxHeight: 180, overflowY: 'auto' }}>
      {stages.map(s => <div className="qh-stage" key={s.key}>
        <Checkbox disabled={!total(s.hours)} checked={picked.includes(s.key)}
          onChange={e => setPicked(e.target.checked ? [...picked, s.key] : picked.filter(k => k !== s.key))}>
          {s.key} · {s.title}
        </Checkbox>
        <span>{total(s.hours) ? format(total(s.hours)) + ' ч' : 'Без оценки'}</span>
      </div>)}
    </div>
    <Button size="small" disabled={!total(sums)} onClick={() => onUse(sums)}>
      Подставить {format(total(sums))} ч
    </Button>
    <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 10 }}>
      Часы можно изменить. Выбор эпиков в план не записывается.
    </Typography.Text>
  </details>;
}

/** В сценарии период задан сценарием, в целевых задачах — шапкой страницы. */
export function useTeamEstimate(team: string, enabled: boolean, opoOff: boolean,
  fixed?: { year: number; quarter: number; scenario: string }) {
  const global = useGlobalPeriod().period;
  const { year, quarter } = fixed ?? global;
  const { message } = App.useApp();
  const qc = useQueryClient();
  const scenarios = useScenarios(String(year), String(quarter), undefined, team || undefined);
  const plans = (scenarios.data ?? []).filter(s => s.team === team);
  const [picked, setPicked] = useState('');
  const plan = fixed ? plans.find(s => s.id === fixed.scenario)
    : plans.find(s => s.id === picked) ?? plans.find(s => s.status === 'draft') ?? plans[0];
  const scope = { team, year, quarter, scenario: fixed?.scenario ?? plan?.id };
  const queryKey = ['backlog', 'team-estimates', team, year, quarter, scope.scenario, plan?.status];
  const query = useQuery({
    queryKey, enabled: enabled && !!team && scenarios.isSuccess && (!fixed || !!plan),
    queryFn: ({ signal }) => api.get<Estimates>(url, { ...scope, year: String(year), quarter: String(quarter) }, signal),
  });
  const [editor, setEditor] = useState<{ key: string; title: string; data: Estimate; scope: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const estimates = enabled && team ? query.data : undefined;
  const periodLabel = year + ' · Q' + quarter;
  const approved = plan?.status === 'approved';
  const context = plan ? plan.name + ' · ' + (approved ? 'Утверждён' : 'Черновик') : 'Оценка на ' + periodLabel;
  const scopeKey = JSON.stringify(queryKey);
  const current = editor?.scope === scopeKey ? editor : null;
  const data = current?.data;
  const history = useQuarterHours(current?.key, team);
  const hasInput = data && roles.some(k => data[k] != null);
  const applies = (row: Row) => enabled && team && row.jira_key && row.project_priorities && team in row.project_priorities;

  function apply(row: Row): Row {
    if (!applies(row)) return row;
    const h = estimates?.[row.jira_key!];
    return { ...row, estimate_analyst_hours: h?.analyst ?? null, estimate_dev_hours: h?.dev ?? null,
      estimate_qa_hours: h?.qa ?? null, estimate_opo_hours: h?.opo ?? null, estimate_hours: h ? total(h) : null,
      disputed_roles: [], estimate_candidates: {} };
  }
  function button(row: Pick<Row, 'jira_key' | 'title' | 'project_priorities'>) {
    if (!row.jira_key || !row.project_priorities || !(team in row.project_priorities)
      || !enabled || !team || !query.isSuccess) return null;
    const key = row.jira_key;
    const saved = estimates?.[key];
    return <Button size="small" type="link" style={{ padding: 0, height: 'auto' }} aria-label={'Оценка команды ' + key}
      onClick={e => {
        e.stopPropagation();
        setEditor({ key, title: row.title, scope: scopeKey, data: saved ? { ...pick(saved), version: saved.version } : {} });
      }}>{approved ? 'По кварталам' : saved ? 'Оценка команды' : 'Оценить'}</Button>;
  }
  async function save() {
    if (!current || !data || !hasInput || approved) return;
    setSaving(true);
    try {
      const updated = await api.put<Estimate>(url + '/' + encodeURIComponent(current.key),
        { ...scope, version: data.version, hours: pick(data) });
      qc.setQueryData<Estimates>(queryKey, old => ({ ...old, [current.key]: updated }));
      void qc.invalidateQueries({ queryKey: ['planning'] });
      void qc.invalidateQueries({ queryKey: ['backlog'] });
      void qc.invalidateQueries({ queryKey: ['project-plan'] });
      setEditor(null);
      message.success('Оценка команды сохранена');
    } catch (e) {
      message.error(e instanceof Error ? e.message : 'Не удалось сохранить оценку');
      void query.refetch();
    } finally { setSaving(false); }
  }
  const header = enabled && team && <>
    {!fixed && plans.length > 1 && <Select style={{ minWidth: 240 }} aria-label="Сценарий оценки" value={plan?.id} onChange={setPicked}
      options={plans.map(s => ({ value: s.id, label: s.name + (s.status === 'draft' ? ' · Черновик' : ' · Утверждён') }))} />}
    {(query.isError || scenarios.isError) && <Alert type="warning" title="Оценки команды недоступны" />}
    {current && data && <Modal open width={730} style={{ top: 24 }}
      styles={{ body: { maxHeight: 'calc(100dvh - 175px)', overflowY: 'auto' } }}
      title={(approved ? 'Часы по кварталам' : 'Оценка проекта на квартал') + ' · ' + current.key}
      onCancel={() => setEditor(null)} footer={approved ? null : undefined}
      onOk={save} okButtonProps={{ disabled: !hasInput }} okText="Сохранить оценку" cancelText="Отмена" confirmLoading={saving}>
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 14, minWidth: 0 }}>
        <div><strong>{current.title}</strong><br />
          <Typography.Text type="secondary">{team} · {context}</Typography.Text>
        </div>
        {!approved && <div>
          <div style={{ marginBottom: 8 }}><strong>{periodLabel}</strong> · Часы команды на этот квартал</div>
          <div className="qh-fields">
            {roles.filter(k => k !== 'opo' || !opoOff || !!data.opo).map(k =>
              <label key={k}>{names[k]}<InputNumber min={0} precision={2} placeholder="—" value={data[k] ?? null}
                aria-label={'Проект ' + short[k]} onChange={v => setEditor({ ...current, data: { ...data, [k]: v ?? undefined } })} /></label>)}
            <strong>Итого {hasInput ? format(total(data)) + ' ч' : '—'}</strong>
          </div>
        </div>}
        {history.isFetching && !history.data && <Spin />}
        {history.isError && <Alert type="warning" title="Не удалось загрузить историю проекта" />}
        {history.data && <>
          {!approved && <Suggestions key={current.key} stages={history.data.stages}
            onUse={h => setEditor({ ...current, data: { ...h, version: data.version } })} />}
          <History data={history.data} compact />
        </>}
        <Link to={'/projects/' + encodeURIComponent(current.key)}>Открыть карточку проекта</Link>
      </div>
    </Modal>}
  </>;
  return { apply, button, header, estimates, context,
    missing: (row: Row) => applies(row) && row.estimate_hours == null };
}
