import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';

export type Kind = 'discovery' | 'delivery';
export type Stage = {
  key: string;
  title: string;
  hours: number;
  parent: string;
  parent_title: string;
  category: string | null;
  done: boolean;
  kind: Kind | null;
  peer: string | null;
  version: string | null;
  standalone: boolean;
  expected: string | null;
  jira_links: string[];
  plans: string[];
};
type Index = { items: Stage[]; missing: { key: string; title: string }[]; orphans?: { key: string; title: string }[] };
export const labels = { discovery: 'Discovery', delivery: 'Delivery' };
export const other = (kind: Kind) => kind === 'delivery' ? 'Discovery' : 'Delivery';

export function useProjectStages(team?: string | null) {
  const query = useQuery({
    queryKey: ['backlog', 'stages', team],
    queryFn: () => api.get<Index>('/backlog/stages', { team: team! }),
    enabled: !!team, staleTime: 30_000,
  });
  const index = useMemo(() => {
    const byKey = new Map<string, Stage>();
    const groups = new Map<string, Stage[]>();
    for (const stage of query.data?.items ?? []) {
      byKey.set(stage.key, stage);
      if (!groups.has(stage.parent)) groups.set(stage.parent, []);
      groups.get(stage.parent)!.push(stage);
    }
    return { byKey, groups };
  }, [query.data]);
  return { ...index, ...query };
}

export function suggestion(row: Stage, group: Stage[]) {
  if (row.standalone || row.peer) return [];
  const plausible = group.filter(s => s.key !== row.key && !s.peer && !s.standalone &&
    (!row.kind || s.kind !== row.kind));
  const linked = plausible.filter(s => row.jira_links.includes(s.key));
  if (linked.length) return linked;
  return plausible;
}

export function stageWarning(row: Stage, group: Stage[], period: string, included?: Set<string>) {
  if (row.standalone) return '';
  const peer = group.find(s => s.key === row.peer);
  if (peer) {
    if (row.kind === 'delivery' && !peer.done && included) {
      return included.has(peer.key) ? 'Проверьте порядок этапов в квартале' : 'Discovery ещё не завершён';
    }
    if (row.kind === 'discovery' && included && !included.has(peer.key) && !peer.plans.length && !peer.done) {
      return 'Delivery пока без утверждённого квартала';
    }
    return '';
  }
  if (row.expected && row.expected > period) return '';
  const options = suggestion(row, group);
  if (options.length) return 'Возможная связь · ' + options.map(s => s.key).join(', ');
  return row.kind ? 'Ожидается ' + other(row.kind) + (row.expected ? ' · ' + row.expected : '') : '';
}
