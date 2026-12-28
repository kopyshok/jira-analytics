import type { QuarterProgress } from '../types/api';
import { plural } from './plural';

const labels: Record<QuarterProgress['status'], string> = {
  legacy: 'Результат не фиксировали', work: 'Только работы', unconfirmed: 'Не подтверждено',
  pending: 'Ожидается сдача', partial: 'Частично', missed: 'Не сдано', done: 'Сдано',
};

export function resultLabel(r: QuarterProgress, draft = false) {
  if (r.status === 'legacy' || r.status === 'work') return labels[r.status];
  if (draft) return r.total ? `Сдать · ${r.total} ${plural(r.total, 'этап', 'этапа', 'этапов')}` : 'Сдать · без этапа';
  if (!r.total) return 'Нет связи с этапом';
  return `${labels[r.status]} · этапы ${r.done} из ${r.total}`;
}

export function quarterTotals(rows: QuarterProgress[]) {
  const targets = rows.filter(r => r.status !== 'work' && r.status !== 'legacy');
  return {
    targets: targets.length,
    work: rows.filter(r => r.status === 'work').length,
    missing: targets.filter(r => r.status === 'unconfirmed').length,
    done: targets.filter(r => r.status === 'done').length,
    epics: targets.reduce((n, r) => n + r.total, 0),
    closed: targets.reduce((n, r) => n + r.done, 0),
  };
}
