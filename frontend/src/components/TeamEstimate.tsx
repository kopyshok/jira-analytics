import { useCallback, useEffect, useState } from 'react';
import { Alert, App, Button, InputNumber, Modal, Select, Spin, Typography } from 'antd';
import { Link } from 'react-router';
import { CalculatorOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useGlobalPeriod } from '../hooks/useGlobalPeriod';
import { useScenarios } from '../hooks/usePlanning';
import { defaultScenario, scenarioLabel, scenarioStorageKey } from '../utils/scenarioChoice';
import { api } from '../api/client';
import type { BacklogItemResponse as Row } from '../types/api';
import { History } from './QuarterHours';
import { addHours, format, names, roles, total, useQuarterHours, type Hours } from '../hooks/useQuarterHours';
import { groupNames, projectGroupIds, roleValues, type GroupOption } from '../utils/projectGroups';
import TeamEstimateSuggestions from './TeamEstimateSuggestions';

type Estimate = Partial<Hours> & { version?: string; epic?: string; subgroup_hours?: Record<string, Partial<Hours>> | null };
type Estimates = Record<string, Estimate>;
const short = { analyst: 'АН', dev: 'ПР', qa: 'ТС', opo: 'ОПЭ' };
const url = '/backlog/team-estimates';
const hasHours = (h?: Partial<Hours>) => roles.some(k => h?.[k] != null);

function hoursFields(value: Partial<Hours>, label: string, opoOff: boolean, change: (h: Partial<Hours>) => void) {
  return <div className="qh-fields">
    {roles.filter(k => k !== 'opo' || !opoOff || !!value.opo).map(k =>
      <label key={k}>{names[k]}<InputNumber min={0} precision={2} placeholder="—" value={value[k] ?? null}
        aria-label={label + ' ' + short[k]} onChange={v => change({ ...value, [k]: v ?? undefined })} /></label>)}
    <strong>Итого {hasHours(value) ? format(total(value)) + ' ч' : '—'}</strong>
  </div>;
}

/** В сценарии период задан сценарием, в целевых задачах — шапкой страницы. */
export function useTeamEstimate(team: string, enabled: boolean, opoOff: boolean,
  fixed?: { year: number; quarter: number; scenario: string }, options: readonly GroupOption[] = []) {
  const global = useGlobalPeriod().period;
  const { year, quarter } = fixed ?? global;
  const { message } = App.useApp();
  const qc = useQueryClient();
  const scenarios = useScenarios(String(year), String(quarter), undefined, team || undefined);
  const plans = (scenarios.data ?? []).filter(s => s.team === team && s.year === year && s.quarter === 'Q' + quarter);
  const [picked, setPicked] = useState(() => localStorage.getItem(scenarioStorageKey));
  const plan = fixed ? plans.find(s => s.id === fixed.scenario)
    : plans.find(s => s.id === picked) ?? defaultScenario(plans);
  useEffect(() => {
    if (enabled && !fixed && plan) localStorage.setItem(scenarioStorageKey, plan.id);
  }, [enabled, fixed, plan]);
  const otherDraft = plan?.status === 'draft' && plan.estimate_count === 0
    ? plans.find(s => s.status === 'draft' && s.estimate_count) : undefined;
  const switchDraft = (select: (id: string) => void) => otherDraft && (
    <Button type="link" onClick={() => select(otherDraft.id)}>
      Открыть другой черновик с сохранёнными оценками ({otherDraft.estimate_count})
    </Button>
  );
  const scope = { team, year, quarter, scenario: fixed?.scenario ?? plan?.id };
  const queryKey = ['backlog', 'team-estimates', team, year, quarter, scope.scenario, plan?.status];
  const query = useQuery({
    queryKey, enabled: enabled && !!team && scenarios.isSuccess && (!fixed || !!plan),
    queryFn: ({ signal }) => api.get<Estimates>(url, { ...scope, year: String(year), quarter: String(quarter) }, signal),
  });
  const [editor, setEditor] = useState<{
    key: string; title: string; data: Estimate; scope: string; ids: string[]; previousTotal?: number;
  } | null>(null);
  const [saving, setSaving] = useState(false);
  const estimates = enabled && team ? query.data : undefined;
  const periodLabel = year + ' · Q' + quarter;
  const approved = plan?.status === 'approved';
  const context = plan ? scenarioLabel(plan, plans) + ' · ' + (approved ? 'Утверждён' : 'Черновик') : 'Оценка на ' + periodLabel;
  const scopeKey = JSON.stringify(queryKey);
  const current = editor?.scope === scopeKey ? editor : null;
  const data = current?.data;
  const history = useQuarterHours(current?.key, team);
  const ids = current?.ids ?? [];
  const split = ids.length > 1;
  const hasInput = split ? ids.every(id => hasHours(data?.subgroup_hours?.[id])) : hasHours(data);
  const parts = Object.fromEntries(ids.map(id => [id, roleValues(data?.subgroup_hours?.[id] ?? {})]));
  const sum = addHours(Object.values(parts));
  for (const role of roles) sum[role] = Math.round(sum[role] * 100) / 100;
  const applies = (row: Row) => enabled && team && row.jira_key && row.project_priorities && team in row.project_priorities;

  function apply(row: Row): Row {
    if (!applies(row)) return row;
    const h = estimates?.[row.jira_key!];
    return { ...row, estimate_analyst_hours: h?.analyst ?? null, estimate_dev_hours: h?.dev ?? null,
      estimate_qa_hours: h?.qa ?? null, estimate_opo_hours: h?.opo ?? null, estimate_hours: h ? total(h) : null,
      subgroup_hours: h?.subgroup_hours,
      disputed_roles: [], estimate_candidates: {} };
  }
  const inScenario = !!fixed;
  const ready = query.isSuccess;
  const button = useCallback((row: Pick<Row, 'jira_key' | 'title' | 'project_priorities' | 'subgroup_ids' | 'subgroup_id'>) => {
    if (!row.jira_key || !row.project_priorities || !(team in row.project_priorities)
      || !enabled || !team) return null;
    const key = row.jira_key;
    const saved = estimates?.[key];
    return <Button size="small" type={inScenario ? 'link' : 'default'} style={inScenario ? { padding: 0, height: 'auto' } : undefined}
      aria-label={(inScenario ? 'Оценка команды ' : 'Оценки ') + key}
      disabled={!ready} icon={<CalculatorOutlined />}
      title={approved ? 'Часы по кварталам · Только просмотр' : saved?.epic ? 'Оценка из ' + saved.epic : 'Оценка команды на квартал'}
      onClick={e => {
        e.stopPropagation();
        const groupIds = approved && saved?.subgroup_hours && Object.keys(saved.subgroup_hours).length > 1
          ? Object.keys(saved.subgroup_hours) : projectGroupIds(row);
        const missingSplit = groupIds.length > 1 && !groupIds.every(id => saved?.subgroup_hours?.[id]);
        setEditor({ key, title: row.title, scope: scopeKey, ids: groupIds,
          previousTotal: missingSplit && saved && hasHours(saved) ? total(saved) : undefined,
          data: { ...saved, subgroup_hours: missingSplit ? null : saved?.subgroup_hours } });
      }}>{inScenario ? approved ? 'По кварталам' : 'Оценка' : 'Оценки'}</Button>;
  }, [approved, enabled, estimates, inScenario, ready, scopeKey, team]);
  async function save() {
    if (!current || !data || !hasInput || approved) return;
    setSaving(true);
    try {
      const updated = await api.put<Estimate>(url + '/' + encodeURIComponent(current.key),
        { ...scope, version: data.version, hours: split ? sum : roleValues(data),
          ...(options.length || split ? { subgroup_ids: ids } : {}),
          ...(split && { subgroup_hours: parts }) });
      if (scope.scenario) setPicked(scope.scenario);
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
    {!fixed && plans.length > 1 && <div>
      <Select style={{ minWidth: 240 }} aria-label="Сценарий оценки" value={plan?.id} onChange={setPicked}
        options={plans.map(s => ({ value: s.id, label: scenarioLabel(s, plans) + (s.status === 'draft' ? ' · Черновик' : ' · Утверждён') }))} />
      {switchDraft(setPicked)}
    </div>}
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
        {split && <div>
          {current.previousTotal != null && <Alert type={hasInput ? 'info' : 'warning'} showIcon
            title={(hasInput ? 'Исходная оценка проекта' : 'Общая оценка без разбивки') + ' · ' + format(current.previousTotal) + ' ч'} />}
          {!approved && <Typography.Text type="secondary">
            Введите часы каждой группы за квартал. Если работ нет, укажите 0.
          </Typography.Text>}
          {ids.map(id => {
            const label = groupNames([id], options);
            const value = data.subgroup_hours?.[id] ?? {};
            return <div key={id} style={{ margin: '12px 0' }}>
              <strong>{label}</strong>
              {approved
                ? (hasHours(value) ? ' · ' + format(total(value)) + ' ч' : ' · нет разбивки')
                : hoursFields(value, label, opoOff, h => setEditor({
                  ...current, data: { ...data, subgroup_hours: { ...data.subgroup_hours, [id]: h } },
                }))}
            </div>;
          })}
          {(!approved || hasInput) && <strong>Итого по проекту {format(total(sum))} ч</strong>}
        </div>}
        {!approved && !split && <div>
          <div style={{ marginBottom: 8 }}><strong>{periodLabel}</strong> · Часы команды на этот квартал</div>
          {hoursFields(data, 'Проект', opoOff, h => setEditor({ ...current, data: h }))}
        </div>}
        {history.isFetching && !history.data && <Spin />}
        {history.isError && <Alert type="warning" title="Не удалось загрузить историю проекта" />}
        {history.data && <>
          {!approved && !split && <TeamEstimateSuggestions key={current.key} stages={history.data.stages} source={data.epic}
            onUse={h => setEditor({ ...current, data: { ...h, version: data.version } })} />}
          <History data={history.data} compact />
        </>}
        <Link to={'/projects/' + encodeURIComponent(current.key)}>Открыть карточку проекта</Link>
      </div>
    </Modal>}
  </>;
  return { apply, button, header, estimates, context, switchDraft, scenarioId: scope.scenario,
    missing: (row: Row) => applies(row) && row.estimate_hours == null };
}
