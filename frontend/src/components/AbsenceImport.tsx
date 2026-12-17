import { useMemo, useState } from 'react';
import { Alert, App, Button, Checkbox, Input, Modal, Select, Space, Table, Tag, Typography } from 'antd';
import { FileExcelOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { useAiEnabled } from '../hooks/useAiEnabled';
import type { AbsenceReason, AbsenceResponse, EmployeeResponse } from '../types/api';
import { calendarDays, checkRows, guess, iso, makeDrafts, markers, matchName } from './absenceImportUtils';
import type { Draft, Mapping, Sheet } from './absenceImportUtils';

const url = '/capacity/absences/import';

type Props = {
  employees: EmployeeResponse[];
  selectedTeams: string[];
  absences: AbsenceResponse[];
  reasons: AbsenceReason[];
};

export default function AbsenceImport(props: Props) {
  const [open, setOpen] = useState(false);
  return <>
    <Button icon={<FileExcelOutlined />} onClick={() => setOpen(true)}>Импорт отпусков из Excel</Button>
    {open && <ImportDialog {...props} close={() => setOpen(false)} />}
  </>;
}

function ImportDialog({ employees, selectedTeams, absences, reasons, close }: Props & { close: () => void }) {
  const { notification } = App.useApp();
  const qc = useQueryClient();
  const ai = useAiEnabled();
  const teams = selectedTeams.length ? selectedTeams :
    [...new Set(employees.flatMap(e => (e.teams ?? []).map(t => t.team)))].sort();
  const [team, setTeam] = useState(teams.length === 1 ? teams[0] : '');
  const planned = reasons.filter(r => r.is_planned);
  const [reason, setReason] = useState(planned.find(r => /^отпуск$/i.test(r.label))?.id);
  const members = useMemo(() => employees.filter(e => e.is_active && e.teams?.some(t => t.team === team)), [team, employees]);
  const [sheets, setSheets] = useState<Sheet[]>([]);
  const [index, setIndex] = useState(0);
  const [map, setMap] = useState<Mapping>({ header: 0, mode: 'list' });
  const [rows, setRows] = useState<Draft[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [fileName, setFileName] = useState('');
  const [hint, setHint] = useState('');
  const sheet = sheets[index];
  const preview = rows.length > 0;
  const labels = sheet?.rows[map.header] ?? [];
  const columns = labels.map((v, i) => ({ value: i, label: (i + 1) + ' · ' + (v || 'без названия') }));
  const calendar = map.mode === 'calendar';
  const choices = useMemo(() => sheet && calendar ? markers(sheet, map.header) : [], [sheet, calendar, map.header]);
  const problems = useMemo(() => checkRows(rows, members, team, absences), [rows, members, team, absences]);
  const ready = problems.filter(p => !p).length;
  const skipped = rows.filter(r => r.skip).length;
  const revise = (i: number, patch: Partial<Draft>) => setRows(prev => prev.map((r, n) => n === i ? { ...r, ...patch } : r));

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError('');
    try { await action(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  function selectSheet(book: Sheet[], n: number) {
    const current = book[n];
    setIndex(n);
    setMap(current.mapping ?? guess(current));
    setHint(current.mapping ? 'Применён сохранённый шаблон команды.' : 'Проверьте строку заголовков и столбцы.');
    setError('');
  }

  async function upload(file: File) {
    setSheets([]);
    if (!/\.xlsx$/i.test(file.name) || file.size > 5 * 1024 ** 2) throw new Error('Выберите файл .xlsx до 5 МБ.');
    const book = await api.post<Sheet[]>(url + '/scan?team=' + encodeURIComponent(team), file);
    setSheets(book);
    selectSheet(book, 0);
  }

  async function suggest() {
    const sample = sheet.rows.slice(map.header + 1, map.header + 21);
    const stats = labels.map((label, col) => ({
      label: wordsForHint(label),
      dates: sample.filter(r => iso(r[col])).length,
      texts: sample.filter(r => r[col] && !iso(r[col])).length,
      names: sample.filter(r => matchName(r[col] ?? '', members)).length,
    }));
    const result = await api.post<Pick<Mapping, 'person' | 'start' | 'end'>>(url + '/suggest', stats);
    setMap({ ...map, ...result });
    setHint('ИИ предложил столбцы. Проверьте, что конец — последний день отпуска.');
  }

  function prepare() {
    setError('');
    if (map.person == null) return setError('Выберите столбец сотрудника.');
    if (calendar) {
      const days = calendarDays(sheet, map.header);
      if (!days.length || new Set(days.map(d => d.date)).size !== days.length || days.some(d => d.col === map.person)) {
        return setError('Нужны уникальные полные даты в шапке календаря и отдельный столбец ФИО.');
      }
      if (!map.marker || !choices.includes(map.marker)) return setError('Выберите обозначение отпуска.');
    } else if (map.start == null || map.end == null || new Set([map.person, map.start, map.end]).size !== 3) {
      return setError('Выберите три разных столбца.');
    }
    const result = makeDrafts(sheet, map, members);
    if (!result.length) return setError('Периоды не найдены. Проверьте лист и обозначения.');
    if (result.length > 1000) return setError('За один раз можно проверить до 1 000 записей. Разделите лист.');
    setRows(result);
  }

  async function save() {
    const selected = rows.filter((_, n) => !problems[n]).map(({ employee_id, start_date, end_date }) =>
      ({ employee_id, start_date, end_date }));
    try {
      const result = await api.post<{ created: number }>(url, {
        team, reason_id: reason, signature: sheet.signature, mapping: map, rows: selected,
      });
      notification.success({ title: 'Добавлено отпусков — ' + result.created });
      close();
    } finally {
      void qc.invalidateQueries({ queryKey: ['capacity'] });
      void qc.invalidateQueries({ queryKey: ['capacity-diff'] });
      void qc.invalidateQueries({ queryKey: ['planning'] });
    }
  }

  const field = (key: 'person' | 'start' | 'end', title: string) => (
    <label>{title}<br /><Select style={{ width: 220 }} disabled={busy} placeholder="Выберите столбец"
      value={map[key] ?? undefined} options={columns} onChange={v => setMap({ ...map, [key]: v })} /></label>
  );
  return <Modal open width={1040} title="Импорт отпусков из Excel" onCancel={close} closable={!busy}
    keyboard={!busy} mask={{ closable: false }} footer={<Space>
      <Button disabled={busy} onClick={close}>Отмена</Button>
      {preview && <Button disabled={busy} onClick={() => { setRows([]); setError(''); }}>Вернуться и сбросить правки</Button>}
      {preview
        ? <Button type="primary" loading={busy} disabled={!ready || !reason} onClick={() => void run(save)}>Добавить · {ready}</Button>
        : <Button type="primary" disabled={!sheet || busy || !reason} onClick={prepare}>Проверить строки</Button>}
    </Space>}>
    <Space orientation="vertical" size={14} style={{ width: '100%' }}>
      <Space wrap>
        <label>Команда<br /><Select style={{ width: 330 }} disabled={busy || preview} value={team || undefined}
          placeholder="Выберите команду" showSearch options={teams.map(value => ({ value }))}
          onChange={v => { setTeam(v); setSheets([]); setError(''); }} /></label>
        <label>Плановое отсутствие<br /><Select style={{ width: 250 }} disabled={busy} value={reason}
          placeholder="Выберите причину" options={planned.map(r => ({ value: r.id, label: r.label }))} onChange={setReason} /></label>
      </Space>
      {!planned.length && <Alert type="warning" title="В справочнике нет активных плановых причин отсутствия." />}
      {error && <Alert type="error" showIcon title={error} />}
      {!preview && <>
        <Typography.Text type="secondary">Один лист за раз · .xlsx до 5 МБ · все периоды листа, включая другие кварталы</Typography.Text>
        <input key={team} type="file" accept=".xlsx" disabled={!team || busy} onChange={e => {
          const file = e.target.files?.[0];
          e.target.value = '';
          if (file) {
            setFileName(file.name);
            void run(() => upload(file));
          }
        }} />
        {fileName && <Typography.Text>Файл: {fileName}</Typography.Text>}
        {busy && <Typography.Text>Обработка…</Typography.Text>}
        {sheet && <>
          <Space wrap>
            <label>Лист<br /><Select style={{ width: 210 }} value={index} disabled={busy}
              options={sheets.map((s, i) => ({ label: s.name, value: i }))} onChange={n => selectSheet(sheets, n)} /></label>
            <label>Заголовки<br /><Select style={{ width: 330 }} disabled={busy} value={map.header}
              options={sheet.rows.map((r, i) => ({ value: i, label: (i + 1) + ' · ' + r.slice(0, 6).join(' / ').slice(0, 90) }))}
              onChange={n => { setMap(guess(sheet, n)); setHint(''); }} /></label>
            <label>Вид таблицы<br /><Select style={{ width: 175 }} disabled={busy} value={map.mode}
              options={[{ value: 'list', label: 'Список периодов' }, { value: 'calendar', label: 'Календарь' }]}
              onChange={mode => setMap({ ...map, mode })} /></label>
          </Space>
          <Space wrap align="end">
            {field('person', 'Сотрудник')}
            {calendar ? <label>Отпуск в календаре<br /><Select style={{ width: 240 }} disabled={busy}
              value={map.marker ?? undefined} placeholder="Цвет или отметка" onChange={marker => setMap({ ...map, marker })}
              options={choices.map(value => ({ value, label: value.startsWith('color:')
                ? <Tag color={value.startsWith('color:#') ? value.slice(6) : undefined}>Цвет {value.slice(6)}</Tag>
                : 'Текст · ' + value.slice(5) }))} /></label>
              : <>{field('start', 'Первый день')}{field('end', 'Последний день включительно')}
                {ai.enabled && !ai.isLoading && <Button disabled={busy} onClick={() => void run(suggest)}>Подобрать с ИИ</Button>}</>}
          </Space>
          <Typography.Text type="secondary">{hint} {calendar
            ? 'В шапке нужны полные даты. Поддерживается сплошная заливка или текст.'
            : 'ИИ получает только типы данных, количество совпадений и служебные слова из заголовков.'}</Typography.Text>
        </>}
      </>}
      {preview && <>
        <Alert type={ready + skipped === rows.length ? 'info' : 'warning'} showIcon
          title={sheet.name + ' · Готово ' + ready + ' из ' + rows.length + ' · Пропущено ' + skipped + ' · Требует проверки ' + (rows.length - ready - skipped)}
          description="Будут добавлены только готовые записи со всех страниц. Исправьте строки или снимите галочки. Шаблон сохранится для вас в этой команде." />
        <Table<Draft & { n: number }> size="small" rowKey="n" dataSource={rows.map((r, n) => ({ ...r, n }))}
          pagination={{ pageSize: 10, showSizeChanger: false }} scroll={{ x: 980 }}
          columns={[
            { title: 'Строка', width: 90, render: (_, r) => <Checkbox checked={!r.skip} disabled={busy} onChange={e => revise(r.n, { skip: !e.target.checked })}>{r.line}</Checkbox> },
            { title: 'В файле', dataIndex: 'name', width: 155, ellipsis: true },
            { title: 'Сотрудник', render: (_, r) => <Select style={{ width: '100%' }} disabled={busy || r.skip} value={r.employee_id}
              showSearch={{ optionFilterProp: 'label' }} placeholder="Выберите" onChange={employee_id => revise(r.n, { employee_id })}
              options={members.map(m => ({ value: m.id, label: m.display_name + ' · ' + (m.email || m.jira_account_id) }))} /> },
            ...(['start_date', 'end_date'] as const).map(key => ({
              title: key === 'start_date' ? 'Начало' : 'Конец', width: 156, render: (_: unknown, r: Draft & { n: number }) =>
                <Input style={{ width: 136 }} disabled={busy || r.skip} type={iso(r[key]) ? 'date' : 'text'} value={r[key]}
                  placeholder="ДД.ММ.ГГГГ" onChange={e => revise(r.n, { [key]: iso(e.target.value) || e.target.value })} />,
            })),
            { title: 'Проверка', width: 190, render: (_, r) => <Typography.Text type={r.skip ? 'secondary' : problems[r.n] ? 'danger' : 'success'}>{problems[r.n] || 'Готово'}</Typography.Text> },
          ]} />
      </>}
    </Space>
  </Modal>;
}

function wordsForHint(label: string) {
  return label.toLowerCase().replace(/[^а-яёa-z]+/g, ' ').trim().slice(0, 100);
}
