import type { QuarterProgress } from '../../types/api';
import { quarterTotals } from '../../utils/quarterProgress';

export function ResultTotals({ rows, draft }: { rows: QuarterProgress[]; draft?: boolean }) {
  const { targets, work, missing, done, epics, closed } = quarterTotals(rows);
  if (!targets && !work) return null;
  return <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '4px 16px', fontSize: 13 }}>
    {targets > 0 && (draft ? <b>К сдаче {targets}</b> :
      <b>Выполнено {done} из {targets} обязательств · {Math.round(100 * done / targets)}%</b>)}
    {epics > 0 && <span>Этапы {draft ? `· ${epics}` : `${closed} из ${epics} в срок`}</span>}
    {missing > 0 && <span style={{ color: 'var(--ink-warn, #ffc65c)' }}>Без подтверждения · {missing}</span>}
    {work > 0 && <span>Только работы · {work}</span>}
  </div>;
}
