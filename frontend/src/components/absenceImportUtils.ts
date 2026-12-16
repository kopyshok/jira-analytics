import dayjs from 'dayjs';
import type { AbsenceResponse, EmployeeResponse } from '../types/api';

export type Mapping = {
  header: number;
  person?: number;
  start?: number;
  end?: number;
  mode: 'calendar' | 'list';
  marker?: string;
};
export type Sheet = {
  name: string;
  header: number;
  rows: string[][];
  colors: Record<string, string>;
  mapping: Mapping | null;
  signature: string;
};
export type Draft = {
  line: number;
  name: string;
  employee_id?: string;
  start_date: string;
  end_date: string;
  skip?: boolean;
};
type Member = Pick<EmployeeResponse, 'id' | 'display_name' | 'teams'>;

export function iso(value = '') {
  const match = /^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$/.exec(value);
  const date = match ? [match[3], match[2].padStart(2, '0'), match[1].padStart(2, '0')].join('-') : value;
  return /^\d{4}-\d\d-\d\d$/.test(date) && dayjs(date).format('YYYY-MM-DD') === date ? date : '';
}

const words = (s: string) => s.toLowerCase().replaceAll('ё', 'е').split(/[\s.,]+/).filter(Boolean);

export function matchName(name: string, members: Member[]) {
  const parts = words(name);
  if (!parts.length || parts[0].length < 2) return;
  const matches = members.filter(m => {
    const full = words(m.display_name);
    // В выгрузке есть отчество, а в Jira могут быть только фамилия и имя.
    if (full.length === 2 && parts.length === 3 && parts[1].length > 1) {
      return parts[0] === full[0] && parts[1] === full[1];
    }
    return parts.every((word, i) => word.length === 1 ? full[i]?.startsWith(word) : word === full[i]);
  });
  return matches.length === 1 ? matches[0].id : undefined;
}

export function guess(sheet: Sheet, header = sheet.header): Mapping {
  const labels = sheet.rows[header].map(v => v.toLowerCase().replaceAll('.', '').trim());
  const find = (re: RegExp) => {
    const i = labels.findIndex(v => re.test(v));
    return i < 0 ? undefined : i;
  };
  return {
    header, person: find(/фио|сотрудник|фамилия|работник|employee|^name$/),
    start: find(/начал|^с$|^от$|start|^from$/),
    end: find(/конец|окончан|^по$|^end$|^to$/),
    mode: sheet.rows[header].some(v => iso(v)) ? 'calendar' : 'list',
  };
}

export function calendarDays(sheet: Sheet, header: number) {
  return sheet.rows[header].map((v, col) => ({ date: iso(v), col })).filter(d => d.date)
    .sort((a, b) => a.date.localeCompare(b.date));
}

export function markers(sheet: Sheet, header: number) {
  const days = calendarDays(sheet, header);
  const choices = new Set<string>();
  sheet.rows.forEach((row, i) => {
    if (i <= header) return;
    for (const { col } of days) {
      const color = sheet.colors[i + ':' + col];
      if (color) choices.add('color:' + color);
      if (row[col] && row[col].length <= 24) choices.add('text:' + row[col]);
    }
  });
  return [...choices];
}

export function makeDrafts(sheet: Sheet, map: Mapping, members: Member[]): Draft[] {
  const days = calendarDays(sheet, map.header);
  const rows: Draft[] = [];
  sheet.rows.forEach((row, i) => {
    if (i <= map.header) return;
    const name = row[map.person!] || '';
    const base = { line: i + 1, name, employee_id: matchName(name, members) };
    if (map.mode === 'list') {
      const start = row[map.start!] || '';
      const end = row[map.end!] || '';
      if (name || start || end) rows.push({ ...base, start_date: iso(start) || start, end_date: iso(end) || end });
      return;
    }
    let period: Draft | undefined;
    for (const { date, col } of days) {
      const color = sheet.colors[i + ':' + col];
      if (!(row[col] && map.marker === 'text:' + row[col]) && !(color && map.marker === 'color:' + color)) continue;
      if (period && dayjs(period.end_date).add(1, 'day').format('YYYY-MM-DD') === date) {
        period.end_date = date;
      } else {
        period = { ...base, start_date: date, end_date: date };
        rows.push(period);
      }
    }
  });
  return rows;
}

export function checkRows(rows: Draft[], members: Member[], team: string, saved: AbsenceResponse[]) {
  const seen = new Map<string, { start_date: string; end_date: string }[]>();
  for (const row of saved) {
    if (!seen.has(row.employee_id)) seen.set(row.employee_id, []);
    seen.get(row.employee_id)!.push(row);
  }
  return rows.map(row => {
    if (row.skip) return 'Пропуск';
    const member = members.find(m => m.id === row.employee_id);
    if (!member) return 'Выберите сотрудника';
    const { start_date: a, end_date: b } = row;
    if (!iso(a) || !iso(b)) return 'Проверьте даты';
    if (a > b) return 'Конец раньше начала';
    if (!member.teams?.some(t => t.team === team && (!t.joined_at || t.joined_at <= a) && (!t.left_at || t.left_at > b))) {
      return 'Вне команды в эти даты';
    }
    const periods = seen.get(member.id) ?? [];
    if (periods.some(p => p.start_date === a && p.end_date === b)) return 'Дубль';
    if (periods.some(p => p.start_date <= b && p.end_date >= a)) return 'Пересечение';
    periods.push(row);
    seen.set(member.id, periods);
    return '';
  });
}
