import { api, boolParam } from './client';

export type FlagCode =
  | 'over' | 'under' | 'decomp' | 'childgap' | 'orphan' | 'alien'
  | 'noest' | 'nospent' | 'idlespent' | 'stale';

export type StatusGroup = 'dev' | 'waiting' | 'todo' | 'done' | 'unassigned';

export interface ReviewedMark {
  flag: FlagCode;
  comment: string | null;
  marked_at: string;
}

export interface DeskIssue {
  id: string;
  key: string;
  summary: string;
  issue_type: string;
  status: string;
  status_group: StatusGroup;
  developer_id: string | null;
  developer_name: string | null;
  parent_id: string | null;
  est_hours: number | null;
  fact_hours: number;
  /** Разбивка часов по людям: владелец и, если есть, другие разработчики. */
  fact_by_person: { name: string; hours: number }[];
  /** Часы других разработчиков — в факт не входят. */
  alien_hours: number;
  days_in_status: number;
  is_analysis: boolean;
  /** Подзадача-декомпозиция: её оценка и часы живут в родителе. */
  is_subtask: boolean;
  /** Подзадача — отдельная работа: стоит под родителем, но считается сама. */
  is_separate_subtask: boolean;
  /** Задача идёт в счётчики и часы: не декомпозиция либо подзадача без родителя. */
  is_standalone: boolean;
  /** Исполнитель в Jira — сам владелец задачи, а не РП или тимлид. */
  assigned_to_owner: boolean;
  /** Задача формирует очередь — по ней строится расшифровка. */
  in_queue: boolean;
  /** Часов в день по «резиновой» задаче; пусто — обычная задача. */
  daily_rate: number | null;
  /** Последний спринт задачи: активный, иначе самый поздний. */
  sprint: string | null;
  /** Все спринты задачи в хронологическом порядке — показываются подсказкой. */
  sprints: string[];
  /** Релиз задачи — версия исправления из Jira. */
  release: string | null;
  flags: FlagCode[];
  signatures: Partial<Record<FlagCode, string>>;
  reviewed: ReviewedMark[];
}

export interface DeskDeveloper {
  developer_id: string;
  display_name: string | null;
  /** Команда человека; «добран точечно» — если выбран поверх команд. */
  team?: string | null;
  total_issues: number;
  in_dev: number;
  /** Задачи, которые человек делает руками сейчас — уже группы «у него». */
  in_progress: number;
  waiting: number;
  todo: number;
  est_hours: number;
  fact_hours: number;
  accuracy: number | null;
  flag_counts: Partial<Record<FlagCode, number>>;
  /** Разбивка задач по статусам; сумма равна total_issues. */
  status_counts: Record<string, number>;
}

export interface DeskWorkload {
  queue_hours: number;
  without_estimate: number;
  available_hours: number;
  queue_days: number | null;
  overloaded: boolean;
  /** Очередь по задачам, где исполнитель — сам разработчик. */
  assigned_hours: number;
  assigned_days: number | null;
  assigned_without_estimate: number;
}

export interface DeskOverview {
  developers: DeskDeveloper[];
  issues: DeskIssue[];
  flag_counts: Partial<Record<FlagCode, number>>;
  workload: Record<string, DeskWorkload>;
  employee_ids: Record<string, string>;
}

export interface DeskSettings {
  status_groups: Record<string, string[]>;
  queue_statuses: string[];
  /** Статусы, в которых работа идёт руками — лимит одновременных задач. */
  wip_statuses: string[];
  /** Статусы, которых раздел не показывает вовсе. */
  hidden_statuses: string[];
  thresholds: Record<string, number>;
  subtask_types: string[];
  /** С какого квартала подзадача — отдельная работа («2026Q4»); пусто — всегда декомпозиция. */
  subtask_cutoff: string;
  assignee_types: string[];
  /** Роли, попадающие в срез. По умолчанию только «Разработчик». */
  developer_roles: string[];
  /** Признаки, выключенные тимлидом: не считаются и нигде не показываются. */
  disabled_flags: FlagCode[];
}

/** Режим среза: открытые сейчас / окно периода / вся история. */
export type DeskMode = 'open' | 'period' | 'all';

/** Шапка раздела целиком — живёт в профиле, переживает выход из раздела. */
export interface DeskFilterPrefs {
  teams: string[];
  developers: string[];
  mode: DeskMode;
  period_start: string | null;
  period_end: string | null;
  show_reviewed: boolean;
  show_done_subtasks: boolean;
  /** Статусы, показываемые счётчиками. Пусто — все статусы среза. */
  status_counters: string[];
  /** Колонки списка задач, убранные с экрана. */
  hidden_columns: string[];
  /** Ширины колонок, растянутых мышкой. Пусто — ширина по умолчанию. */
  column_widths: Record<string, number>;
  /** Список сгруппирован по разработчикам; выключено — сплошной список. */
  group_by_developer: boolean;
  /** Отбор по спринту. Пусто — без отбора. */
  sprints: string[];
  /** Отбор по релизу. Пусто — без отбора. */
  releases: string[];
}

/** Часы на экране — один знак после запятой: суммы списаний дают длинный хвост. */
export const roundHours = (value: number): number => Math.round(value * 10) / 10;

export const FLAG_LABELS: Record<FlagCode, string> = {
  over: 'Перерасход',
  under: 'Недорасход',
  decomp: 'Без декомпозиции',
  childgap: 'Подзадачи недооценены',
  orphan: 'Подзадача без родителя',
  alien: 'Часы другого разработчика',
  noest: 'Нет оценки',
  nospent: 'Нет списаний',
  idlespent: 'Часы в неначатой',
  stale: 'Зависла',
};

export const FLAG_ORDER: FlagCode[] = [
  'over', 'under', 'decomp', 'childgap', 'orphan', 'alien',
  'noest', 'nospent', 'idlespent', 'stale',
];

export const FLAG_ICON: Record<FlagCode, string> = {
  over: '↑', under: '↓', decomp: '⊞', childgap: '⊟', orphan: '⚠', alien: '⇄',
  noest: '∅', nospent: '◔', idlespent: '⏱', stale: '⏳',
};

export const FLAG_COLOR: Record<FlagCode, string> = {
  over: 'red', under: 'gold', decomp: 'orange', childgap: 'volcano',
  orphan: 'magenta', alien: 'cyan',
  noest: 'default', nospent: 'default', idlespent: 'geekblue', stale: 'purple',
};

export const STATUS_GROUP_LABELS: Record<StatusGroup, string> = {
  dev: 'у разработчика',
  waiting: 'ждёт не его',
  todo: 'не начата',
  done: 'закрыта',
  unassigned: 'статус не распределён',
};

export const STATUS_GROUP_COLOR: Record<StatusGroup, string> = {
  dev: 'var(--st-dev, #4ba3ff)',
  waiting: 'var(--st-waiting, #eeb13c)',
  todo: 'var(--st-todo, #788799)',
  done: 'var(--st-done, #3ebd85)',
  unassigned: 'var(--st-unassigned, #a78bfa)',
};

/** Порядок групп: сначала мяч у разработчика, в конце нераспределённые статусы. */
export const STATUS_GROUP_ORDER: StatusGroup[] = ['dev', 'waiting', 'todo', 'done', 'unassigned'];

export function statusGroupOf(
  statusGroups: Record<string, string[]> | undefined,
  status: string,
): StatusGroup {
  for (const group of STATUS_GROUP_ORDER) {
    if ((statusGroups?.[group] ?? []).includes(status)) return group;
  }
  return 'unassigned';
}

/**
 * Статусы в порядке групп — один и тот же порядок во всех раскладках.
 * Внутри группы сохраняется порядок из настроек раздела; статусы, не попавшие
 * ни в одну группу, идут в конце по алфавиту.
 */
export function orderedStatuses(
  statusGroups: Record<string, string[]> | undefined,
  seen: Iterable<string>,
): string[] {
  const rest = new Set(seen);
  const out: string[] = [];
  for (const group of STATUS_GROUP_ORDER) {
    for (const status of statusGroups?.[group] ?? []) {
      if (rest.delete(status)) out.push(status);
    }
  }
  return [...out, ...[...rest].sort((a, b) => a.localeCompare(b))];
}

export const teamDeskApi = {
  overview: (params: {
    teams?: string;
    subgroups?: string;
    developers?: string;
    only_open?: boolean;
    show_reviewed?: boolean;
    show_done_subtasks?: boolean;
    period_start?: string;
    period_end?: string;
  }) =>
    api.get<DeskOverview>('/team-desk/overview', {
      teams: params.teams,
      subgroups: params.subgroups,
      developers: params.developers,
      only_open: boolParam(params.only_open),
      show_reviewed: boolParam(params.show_reviewed),
      show_done_subtasks: boolParam(params.show_done_subtasks),
      period_start: params.period_start,
      period_end: params.period_end,
    }),

  settings: () => api.get<DeskSettings>('/team-desk/settings'),

  filter: () => api.get<DeskFilterPrefs>('/users/me/team-desk-filter'),

  saveFilter: (payload: DeskFilterPrefs) =>
    api.put<DeskFilterPrefs>('/users/me/team-desk-filter', payload),

  refreshIssues: (keys: string[]) =>
    api.post<{ matched: number; total: number }>('/team-desk/refresh-issues', { keys }),

  saveSettings: (payload: DeskSettings) =>
    api.put<DeskSettings>('/team-desk/settings', payload),

  mark: (issueId: string, payload: { flag: FlagCode; signature: string; comment?: string }) =>
    api.post<{ issue_id: string; flag: string; marked_at: string }>(
      `/team-desk/issues/${issueId}/mark`,
      payload,
    ),

  saveDailyRate: (issueId: string, hours: number | null) =>
    api.put<{ issue_id: string; hours: number | null }>(
      `/team-desk/issues/${issueId}/daily-rate`,
      { hours },
    ),

  unmark: (issueId: string, flag: FlagCode) =>
    api.del<{ issue_id: string; flag: string }>(
      `/team-desk/issues/${issueId}/mark?flag=${flag}`,
    ),
};
