import type { MultiTeamProgress, MultiTeamTeamTake, TeamTakeStatus } from '../types/api';

/** Цвет плашки «в плане у K из N · было у M» («взяла» — в плане квартала отсчёта
 *  или позже, уже выполнила либо брала в план раньше):
 *  none — никто не брал (серый), done — в плане или выполнено у всех (зелёный),
 *  alert — кто-то брал, а команда строки ни разу (яркий), neutral — кто-то брал,
 *  и команда строки среди них (или не участник). */
export type ProgressTone = 'none' | 'alert' | 'neutral' | 'done';

export function progressTone(p: MultiTeamProgress): ProgressTone {
  if (p.taken + p.past === 0) return 'none';
  if (p.taken >= p.total) return 'done';
  if (p.own_status === 'not_taken' || p.own_status === 'no_epic') return 'alert';
  return 'neutral';
}

/** Текст плашки: «было у M» — только когда кто-то брал в план в прошлых кварталах. */
export function progressLabel(p: MultiTeamProgress): string {
  return `в плане у ${p.taken} из ${p.total}${p.past > 0 ? ` · было у ${p.past}` : ''}`;
}

/** Работу по RFA уже брала в план (сейчас или раньше) или выполнила другая
 *  команда — не команда строки. */
export function neighborsTaken(p: MultiTeamProgress | null | undefined): boolean {
  return !!p && p.teams.some(
    (t) => (t.status === 'taken' || t.status === 'done' || t.status === 'past') && t.team !== p.own_team,
  );
}

const STATUS_LABEL: Record<TeamTakeStatus, string> = {
  taken: 'в плане',
  done: 'выполнен',
  past: 'был в плане',
  not_taken: 'эпик есть, в план не брали',
  no_epic: 'нет эпика',
};

/** Строка подсказки по одной команде. */
export function teamTakeLine(t: MultiTeamTeamTake): string {
  const head = `${t.team} — ${STATUS_LABEL[t.status]}`;
  if (!t.scenarios.length) return head;
  // У выполненного — квартал последнего утверждённого плана, где он был.
  if (t.status === 'done') return `${head} (${t.scenarios[t.scenarios.length - 1].quarter_label})`;
  return `${head}: ${t.scenarios.map((s) => `${s.quarter_label}, «${s.name}»`).join('; ')}`;
}

const isOne = (n: number) => n % 10 === 1 && n % 100 !== 11;
const isFew = (n: number) => [2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100);

/** «N задач уже брали в план соседи, у вас не включены» — с согласованием числа. */
export function neighborsTakenTitle(n: number): string {
  const word = isOne(n) ? 'задачу' : isFew(n) ? 'задачи' : 'задач';
  return `${n} ${word} уже брали в план соседи, у вас ${isOne(n) ? 'не включена' : 'не включены'}`;
}

type ScenarioRow = { id: string; included: boolean; multi_team_progress?: MultiTeamProgress | null };

/** Строки сценария, которые соседи по RFA уже взяли, а здесь они не включены. */
export function neighborsTakenRowIds(rows: ScenarioRow[]): Set<string> {
  return new Set(
    rows.filter((r) => !r.included && neighborsTaken(r.multi_team_progress)).map((r) => r.id),
  );
}
