import { useQuery } from '@tanstack/react-query';
import { api } from '../api/client';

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

export type Period = {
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
