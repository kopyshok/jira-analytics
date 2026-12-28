import { describe, expect, it } from 'vitest';
import { quarterTotals, resultLabel } from '../../utils/quarterProgress';
import type { QuarterProgress } from '../../types/api';

describe('Сдача за квартал', () => {
  const rows: QuarterProgress[] = [
    { team: 'A', status: 'done', total: 1, done: 1 },
    { team: 'A', status: 'partial', total: 2, done: 1 },
    { team: 'B', status: 'work', total: 0, done: 0 },
    { team: 'B', status: 'legacy', total: 0, done: 0 },
  ];

  it('считает результаты команд и этапы раздельно', () => {
    expect(quarterTotals(rows)).toEqual({ targets: 2, done: 1, closed: 2, epics: 3, missing: 0, work: 1 });
    expect(resultLabel(rows[1])).toBe('Частично · этапы 1 из 2');
    expect(resultLabel(rows[1], true)).toBe('Сдать · 2 этапа');
    expect(resultLabel({ ...rows[1], total: 0 }, true)).toBe('Сдать · без этапа');
  });

  it('оставляет сдачу без этапа в плане', () => {
    expect(quarterTotals([{ team: 'A', status: 'unconfirmed', total: 0, done: 0 }]))
      .toMatchObject({ targets: 1, missing: 1, done: 0, epics: 0 });
    expect(quarterTotals(rows.slice(2)).targets).toBe(0);
  });
});
