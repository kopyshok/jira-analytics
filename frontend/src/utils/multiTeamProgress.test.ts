import { describe, expect, it } from 'vitest';
import type { MultiTeamProgress, TeamTakeStatus } from '../types/api';
import {
  neighborsTaken, neighborsTakenRowIds, neighborsTakenTitle, progressLabel, progressTone, teamTakeLine,
} from './multiTeamProgress';

const progress = (
  own: string | null,
  statuses: Record<string, TeamTakeStatus>,
): MultiTeamProgress => {
  const teams = Object.entries(statuses).map(([team, status]) => ({ team, status, scenarios: [] }));
  return {
    taken: teams.filter((t) => t.status === 'taken' || t.status === 'done').length,
    past: teams.filter((t) => t.status === 'past').length,
    total: teams.length,
    own_team: own,
    own_status: own ? statuses[own] ?? null : null,
    teams,
  };
};

describe('progressTone', () => {
  it('никто не взял — серый', () => {
    expect(progressTone(progress('А', { А: 'not_taken', Б: 'no_epic' }))).toBe('none');
  });

  it('взяли все — зелёный', () => {
    expect(progressTone(progress('А', { А: 'taken', Б: 'taken' }))).toBe('done');
  });

  it('часть взяла: у не взявшей команды — яркий, у взявшей — нейтральный', () => {
    const statuses = { А: 'taken', Б: 'not_taken', В: 'no_epic' } as const;
    expect(progressTone(progress('Б', statuses))).toBe('alert');
    expect(progressTone(progress('В', statuses))).toBe('alert');
    expect(progressTone(progress('А', statuses))).toBe('neutral');
  });

  it('команда строки уже выполнила свой эпик — не жёлтый', () => {
    expect(progressTone(progress('А', { А: 'done', Б: 'not_taken' }))).toBe('neutral');
    expect(progressTone(progress('Б', { А: 'done', Б: 'not_taken' }))).toBe('alert');
    expect(progressTone(progress('А', { А: 'done', Б: 'taken' }))).toBe('done');
  });

  it('команда строки не участник — нейтральный', () => {
    expect(progressTone(progress(null, { А: 'taken', Б: 'not_taken' }))).toBe('neutral');
  });

  it('сосед брал в план только раньше — тоже яркий; у самой бравшей — нейтральный', () => {
    const statuses = { А: 'past', Б: 'not_taken' } as const;
    expect(progressTone(progress('Б', statuses))).toBe('alert');
    expect(progressTone(progress('А', statuses))).toBe('neutral');
  });
});

describe('progressLabel', () => {
  it('«было у M» — только когда кто-то брал в план раньше', () => {
    expect(progressLabel(progress('А', { А: 'taken', Б: 'not_taken' }))).toBe('в плане у 1 из 2');
    expect(progressLabel(progress('А', { А: 'not_taken', Б: 'past' })))
      .toBe('в плане у 0 из 2 · было у 1');
    expect(progressLabel(progress('А', { А: 'done', Б: 'past', В: 'past' })))
      .toBe('в плане у 1 из 3 · было у 2');
  });
});

describe('neighborsTaken', () => {
  it('взяла другая команда', () => {
    expect(neighborsTaken(progress('Б', { А: 'taken', Б: 'not_taken' }))).toBe(true);
  });

  it('соседи уже выполнили свой эпик — тоже взяли', () => {
    expect(neighborsTaken(progress('Б', { А: 'done', Б: 'not_taken' }))).toBe(true);
    expect(neighborsTaken(progress('А', { А: 'done', Б: 'not_taken' }))).toBe(false);
  });

  it('соседи брали в план в прошлых кварталах — тоже считается', () => {
    expect(neighborsTaken(progress('Б', { А: 'past', Б: 'not_taken' }))).toBe(true);
    expect(neighborsTaken(progress('А', { А: 'past', Б: 'not_taken' }))).toBe(false);
  });

  it('взяла только своя команда — не соседи', () => {
    expect(neighborsTaken(progress('А', { А: 'taken', Б: 'not_taken' }))).toBe(false);
  });

  it('никто не взял или плашки нет', () => {
    expect(neighborsTaken(progress('А', { А: 'not_taken', Б: 'no_epic' }))).toBe(false);
    expect(neighborsTaken(null)).toBe(false);
    expect(neighborsTaken(undefined)).toBe(false);
  });
});

describe('teamTakeLine', () => {
  it('в плане — кварталы со сценариями', () => {
    expect(teamTakeLine({
      team: 'Команда А',
      status: 'taken',
      scenarios: [
        { id: 's1', name: 'План IV', quarter_label: '4 кв. 2026' },
        { id: 's2', name: 'План I', quarter_label: '1 кв. 2027' },
      ],
    })).toBe('Команда А — в плане: 4 кв. 2026, «План IV»; 1 кв. 2027, «План I»');
  });

  it('был в плане — прошлые кварталы со сценариями', () => {
    expect(teamTakeLine({
      team: 'Команда Б',
      status: 'past',
      scenarios: [{ id: 's0', name: 'План IV', quarter_label: '4 кв. 2026' }],
    })).toBe('Команда Б — был в плане: 4 кв. 2026, «План IV»');
  });

  it('выполнен — с кварталом последнего плана или без него', () => {
    expect(teamTakeLine({
      team: 'Команда А',
      status: 'done',
      scenarios: [{ id: 's1', name: 'План III', quarter_label: '3 кв. 2026' }],
    })).toBe('Команда А — выполнен (3 кв. 2026)');
    expect(teamTakeLine({ team: 'Б', status: 'done', scenarios: [] })).toBe('Б — выполнен');
  });

  it('не взят и нет эпика', () => {
    expect(teamTakeLine({ team: 'Б', status: 'not_taken', scenarios: [] }))
      .toBe('Б — эпик есть, в план не брали');
    expect(teamTakeLine({ team: 'В', status: 'no_epic', scenarios: [] })).toBe('В — нет эпика');
  });
});

describe('neighborsTakenTitle', () => {
  it('склоняет число задач', () => {
    expect(neighborsTakenTitle(1)).toBe('1 задачу уже брали в план соседи, у вас не включена');
    expect(neighborsTakenTitle(3)).toBe('3 задачи уже брали в план соседи, у вас не включены');
    expect(neighborsTakenTitle(5)).toBe('5 задач уже брали в план соседи, у вас не включены');
    expect(neighborsTakenTitle(11)).toBe('11 задач уже брали в план соседи, у вас не включены');
    expect(neighborsTakenTitle(21)).toBe('21 задачу уже брали в план соседи, у вас не включена');
  });
});

describe('neighborsTakenRowIds', () => {
  it('только не включённые строки, которые взяли соседи', () => {
    const took = progress('Б', { А: 'taken', Б: 'not_taken' });
    const own = progress('Б', { А: 'not_taken', Б: 'taken' });
    expect(neighborsTakenRowIds([
      { id: 'r1', included: false, multi_team_progress: took },
      { id: 'r2', included: true, multi_team_progress: took },
      { id: 'r3', included: false, multi_team_progress: own },
      { id: 'r4', included: false, multi_team_progress: null },
      { id: 'r5', included: false },
    ])).toEqual(new Set(['r1']));
  });
});
