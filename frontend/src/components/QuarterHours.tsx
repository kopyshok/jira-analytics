import { useState } from 'react';
import { Alert, Card, Select, Spin, Typography } from 'antd';
import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';
import './QuarterHours.css';

export const roles = ['analyst', 'dev', 'qa', 'opo'] as const;
export type Hours = Record<typeof roles[number], number>;
export const names = { analyst: 'Анализ', dev: 'Разработка', qa: 'Тестирование', opo: 'ОПЭ' };
export const format = (v: number) => v.toLocaleString('ru-RU', { maximumFractionDigits: 2 });
export const total = (h: Partial<Hours>) => roles.reduce((s, k) => s + (h[k] ?? 0), 0);
export const addHours = (values: Hours[]) => {
  const sums = { analyst: 0, dev: 0, qa: 0, opo: 0 };
  for (const h of values) for (const k of roles) sums[k] += h[k];
  return sums;
};

type Period = {
  year: number; quarter: number; team: string; name?: string; revision?: number; hours?: Hours; fact?: number;
};
export type QuarterData = {
  key: string;
  periods: Period[];
  drafts: Period[];
  estimates?: (Period & { status: 'base' | 'unselected' })[];
  stages: { key: string; title: string; hours: Hours }[];
};

export function useQuarterHours(key?: string, team?: string) {
  return useQuery({
    queryKey: ['backlog', 'project-quarters', key, team],
    enabled: !!key,
    queryFn: ({ signal }) => api.get<QuarterData | null>('/backlog/project-quarters/' + encodeURIComponent(key!),
      team ? { team } : {}, signal),
  });
}

export function History({ data, compact = false }: { data: QuarterData; compact?: boolean }) {
  const [picked, setPicked] = useState('');
  const saved = [...(data.estimates ?? []), ...data.drafts.map(r => ({ ...r, status: 'draft' as const }))]
    .sort((a, b) => a.year - b.year || a.quarter - b.quarter || a.team.localeCompare(b.team));
  const teams = [...new Set([...data.periods, ...saved].map(row => row.team))].sort();
  const team = teams.includes(picked) ? picked : '';
  const shown = (row: Period) => !team || row.team === team;
  const periods = data.periods.filter(shown);
  const estimates = saved.filter(shown);
  const sums = addHours(periods.flatMap(r => r.hours ? [r.hours] : []));
  const fact = periods.reduce((s, r) => s + (r.fact ?? 0), 0);
  const columns = roles.filter(k => k !== 'opo' || sums.opo || estimates.some(r => r.hours?.opo));
  const showTeam = !compact && !team && teams.length > 1;
  const cells = (h?: Hours) => <>
    {columns.map(k => <td key={k}>{h ? format(h[k]) : '—'}</td>)}
    <td className="qh-plan">{h ? format(total(h)) : '—'}</td>
  </>;
  const labels = { base: 'Без сценария', unselected: 'Вне плана', draft: 'В черновике' };
  const rows = (items: Period[]) => items.map((r, i) => (
    <tr key={i}>
      <th scope="row" title={r.revision ? r.name + ' · версия ' + r.revision : r.name}>{r.year} · Q{r.quarter}
        {showTeam && <small>{r.team}</small>}
      </th>
      {cells(r.hours)}
      <td>{r.fact == null ? '—' : format(r.fact)}</td>
    </tr>
  ));
  if (!teams.length) return <Typography.Text type="secondary">Пока нет оценок и списаний по проекту.</Typography.Text>;
  return <section className="qh" aria-label="Часы проекта по кварталам">
    <div className="qh-heading">
      <strong>{estimates.length ? 'Сохранённые оценки по кварталам' : compact ? 'История команды' : 'План и факт по кварталам'} · ч</strong>
      {!compact && teams.length > 1 && <Select size="small" aria-label="Команда проекта" value={team}
        onChange={setPicked} style={{ maxWidth: '100%', minWidth: 180 }}
        options={['', ...teams].map(t => ({ value: t, label: t || 'Все команды' }))} />}
    </div>
    {estimates.length > 0 && <>
      <div className="qh-scroll" style={{ maxHeight: compact ? 210 : 330 }}>
        <table aria-label="Сохранённые оценки по кварталам">
          <thead><tr><th>Квартал</th><th style={{ textAlign: 'left' }}>Статус</th>
            {columns.map(k => <th key={k}>{names[k]}</th>)}<th>Всего</th></tr></thead>
          <tbody>
            {estimates.map((r, i) => <tr key={i}>
              <th scope="row">{r.year} · Q{r.quarter}{showTeam && <small>{r.team}</small>}</th>
              <td style={{ textAlign: 'left' }}>{labels[r.status]}{r.name && <small>{r.name}</small>}</td>
              {cells(r.hours)}
            </tr>)}
          </tbody>
        </table>
      </div>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        Эти оценки не входят в утверждённый план.
      </Typography.Text>
    </>}
    {periods.length > 0 && <>
    {estimates.length > 0 && <strong>{compact ? 'История команды' : 'План и факт по кварталам'} · ч</strong>}
    <div className="qh-scroll" style={{ maxHeight: compact ? 325 : 420 }}>
      <table>
        <thead><tr><th>Квартал</th>{columns.map(k => <th key={k}>{names[k]}</th>)}<th>План</th><th>Факт</th></tr></thead>
        <tbody>
          {!compact && <tr className="qh-total"><th scope="row">За всё время</th>{cells(sums)}<td>{format(fact)}</td></tr>}
          {rows(periods)}
          {compact && <tr className="qh-total"><th scope="row">За всё время</th>{cells(sums)}<td>{format(fact)}</td></tr>}
        </tbody>
      </table>
    </div>
    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
      План по последнему утверждению за квартал. Факт по команде сотрудника в день списания.
    </Typography.Text>
    </>}
  </section>;
}

export function ProjectQuarters({ projectKey }: { projectKey: string }) {
  const query = useQuarterHours(projectKey);
  if (query.isError) return <Alert type="warning" title="Не удалось загрузить часы по кварталам" />;
  if (query.isLoading) return <Spin style={{ margin: 12 }} />;
  if (!query.data) return null;
  return <Card size="small" style={{ margin: 12 }} title={'Проект ' + query.data.key}>
    <History key={projectKey} data={query.data} />
  </Card>;
}
