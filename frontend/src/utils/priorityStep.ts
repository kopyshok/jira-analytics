export const PRIORITY_MIN = 1;
export const PRIORITY_MAX = 10;

export const PRIORITY_HINT = '1 — самый высокий, 10 — самый низкий';

export type PriorityStep = 'up' | 'down';

/** 1 — высший, поэтому ▲ уменьшает число, ▼ увеличивает. Пустой ниже всех: ▲ ставит 10, ▼ ничего не делает. */
export function stepPriority(current: number | null, dir: PriorityStep): number | null {
  if (current == null) return dir === 'up' ? PRIORITY_MAX : null;
  return Math.min(PRIORITY_MAX, Math.max(PRIORITY_MIN, dir === 'up' ? current - 1 : current + 1));
}

/** Ввод числа руками: пустое или нечисло — прежнее значение (очистка не поддерживается), иначе в пределах 1..10. */
export function parsePriorityInput(raw: string, previous: number | null): number | null {
  const parsed = raw === '' ? NaN : parseInt(raw, 10);
  if (isNaN(parsed)) return previous;
  return Math.min(PRIORITY_MAX, Math.max(PRIORITY_MIN, parsed));
}

export function canStepPriority(current: number | null, dir: PriorityStep): boolean {
  if (current == null) return dir === 'up';
  return dir === 'up' ? current > PRIORITY_MIN : current < PRIORITY_MAX;
}
