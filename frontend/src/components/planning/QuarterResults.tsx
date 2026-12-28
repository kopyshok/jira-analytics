import { useState } from 'react';
import { Alert, App, Button, Checkbox, Input, Modal, Radio, Space, Spin, Tag } from 'antd';
import { ExportOutlined, FlagOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import type { QuarterProgress, QuarterResult } from '../../types/api';
import type { PlanningPageState } from '../../pages/PlanningPage';
import { useJiraBrowseUrl } from '../../hooks/useSettings';
import { ResultTotals } from './QuarterProgress';
import { resultLabel } from '../../utils/quarterProgress';
import { plural } from '../../utils/plural';

type Results = Record<string, QuarterResult>;
type Choice = Pick<QuarterResult, 'mode' | 'goal' | 'ids'>;
type Versions = Record<string, string | null>;

const KIND = { discovery: 'Discovery', delivery: 'Delivery' };
const MUTED = { fontSize: 12, color: 'var(--dim-text, #8fa3bf)' };
const WARN = { color: 'var(--ink-warn, #ffc65c)' };
const date = (d: string) => d.split('-').reverse().join('.');
const pick = (r: QuarterResult): Choice => ({ mode: r.mode, goal: r.goal, ids: r.ids });
const untypedEpics = (n: number) => `${n} ${plural(n, 'эпик', 'эпика', 'эпиков')} без типа этапа`;
const resultsKey = (scenarioId: string) => ['planning', 'results', scenarioId];

/** Что отправить на сервер; null — правка ничего не изменила. */
function payload(c: Choice, was: QuarterResult): Choice | null {
  const next: Choice = c.mode === 'deliver' ? { mode: c.mode, goal: c.goal.trim(), ids: c.ids } : { mode: 'work', goal: '', ids: [] };
  const same = next.mode === was.mode && next.goal === was.goal
    && next.ids.length === was.ids.length && next.ids.every(id => was.ids.includes(id));
  return same ? null : next;
}

const lost = (c: Choice, row: QuarterResult) => c.ids.filter(id => !row.options.some(o => o.id === id));
const invalid = (c: Choice, row: QuarterResult) =>
  c.mode === 'deliver' && ((!c.goal.trim() && !c.ids.length) || lost(c, row).length > 0);

const putResult = (scenarioId: string, allocId: string, team: string, draft: boolean, version: string | null, c: Choice) =>
  api.put(`/planning/scenarios/${scenarioId}/results/${allocId}`, { team, approved: !draft, version, ...c });

type FieldsProps = {
  row: QuarterResult;
  /** Результат на момент открытия окна: от него считаются правка и права после утверждения. */
  was: QuarterResult;
  value: Choice;
  onChange: (value: Choice) => void;
  draft: boolean;
  /** Строка общего окна: без длинных пояснений. */
  compact?: boolean;
};

function ResultFields({ row, was, value, onChange, draft, compact }: FieldsProps) {
  const browse = useJiraBrowseUrl();
  const deliver = value.mode === 'deliver';
  // Принятую сдачу после утверждения можно только дополнить этапами.
  const accepted = !draft && was.mode === 'deliver';
  const missing = lost(value, row);
  const set = (patch: Partial<Choice>) => onChange({ ...value, ...patch });
  const canAdd = row.options.some(e => !was.ids.includes(e.id));
  return <Space orientation="vertical" size={compact ? 8 : 14} style={{ width: '100%' }}>
    {accepted ? <Tag>{resultLabel(row)}</Tag> : <Radio.Group optionType="button" buttonStyle="solid" value={value.mode}
      size={compact ? 'small' : undefined}
      options={[{ value: 'deliver', label: 'Сдать в квартале' }, { value: 'work', label: 'Только работы' }]}
      onChange={e => set({ mode: e.target.value })} />}
    {row.late && <div style={MUTED}>Сдача назначена после утверждения плана · {date(row.late)}</div>}
    {!deliver ? !compact && <div>Часы остаются в плане команды. Сдача в этом квартале не требуется.</div> : <>
      {accepted ? was.goal && <div style={{ overflowWrap: 'anywhere' }}>{was.goal}</div> :
        <label>{value.ids.length ? 'Что будет готово к концу квартала (необязательно)' : 'Что будет готово к концу квартала'}
          <Input.TextArea value={value.goal} maxLength={500} autoSize={{ minRows: compact ? 1 : 2, maxRows: 5 }}
            placeholder="Например, бухгалтер видит расхождения по оплатам за день" onChange={e => set({ goal: e.target.value })} />
        </label>}
      {!compact && (draft || !accepted || canAdd) && <div>
        {draft ? 'Отметьте этапы команды, которые будут закрыты до конца квартала, или опишите результат.' :
          accepted ? 'Можно добавить этап без изменения часов. Для сдачи нужны все отмеченные этапы. Снять связь можно только в черновике.' :
            'Сдачу можно назначить без возврата в черновик: часы и утверждённая версия не меняются. Снять её потом можно только в черновике.'}
      </div>}
      {row.options.map(e => <div key={e.id}>
        <Checkbox checked={value.ids.includes(e.id)} disabled={!draft && was.ids.includes(e.id)}
          onChange={ev => set({ ids: ev.target.checked ? [...value.ids, e.id] : value.ids.filter(id => id !== e.id) })}>
          <Tag>{KIND[e.kind]}</Tag><b>{e.key}</b> · {e.title}
        </Checkbox>
        <div style={{ paddingLeft: 24, fontSize: 12 }}>
          {e.closed ? `${e.done ? 'Сдано' : 'Позже срока'} · ${date(e.closed)}` : e.status}
          {e.hours != null && ` · оценка ${e.hours} ч`}
          {e.due && !e.closed && <span style={e.due > row.end ? WARN : undefined}>
            {` · срок ${date(e.due)}`}{e.due > row.end && ' — позже конца квартала'}</span>}
          {browse(e.key) && <> · <a href={browse(e.key)!} target="_blank" rel="noreferrer"
            aria-label={`Открыть ${e.key} в Jira`}>Jira <ExportOutlined /></a></>}
        </div>
      </div>)}
      {!row.options.length && <div>{row.untyped
        ? `У команды под этим проектом ${untypedEpics(row.untyped)}. Задайте тип (Discovery или Delivery) в «Целевых задачах» — этап появится здесь.`
        : 'У команды пока нет этапов под этим проектом. Создайте эпик в Jira: после синхронизации он появится здесь.'}</div>}
      {!!row.options.length && !!row.untyped && <div style={MUTED}>
        Ещё {untypedEpics(row.untyped)} — в списке {plural(row.untyped, 'его', 'их', 'их')} нет. Тип задаётся в «Целевых задачах».</div>}
      {!!missing.length && <Alert type="warning" title="Связанный эпик отменён или потерял тип этапа."
        description={draft ? <Button onClick={() => set({ ids: value.ids.filter(id => !missing.includes(id)) })}>Убрать недоступные связи</Button> :
          'Проверьте этапы в целевых задачах или верните сценарий в черновик.'} />}
      {!value.ids.length && (compact ? <div style={{ ...MUTED, ...WARN }}>Без этапа сдача останется неподтверждённой.</div> :
        <Alert type="warning" showIcon
          title={draft ? 'Можно утвердить без этапа' : 'Сдача пока не подтверждена'}
          description="После создания эпика и синхронизации привяжите его здесь. Без связи обязательство останется в плане, но сдача не засчитается." />)}
    </>}
  </Space>;
}

/** Итоги черновика по ещё не сохранённому выбору. */
const preview = (values: Choice[]): QuarterProgress[] => values.map(c => ({
  team: '', done: 0, total: c.mode === 'deliver' ? c.ids.length : 0,
  status: c.mode === 'work' ? 'work' : c.ids.length ? 'pending' : 'unconfirmed',
}));

type WindowProps = {
  scenarioId: string;
  team: string;
  draft: boolean;
  rows: Results;
  /** Порядок строк сценария. */
  order: string[];
  /** Окно открыто кнопкой «Утвердить»: после сохранения утверждаем план. */
  approval?: PlanningPageState['approval'];
  close: () => void;
};

/** Все проекты сценария одним списком: вместо окна на каждый проект. */
function ResultsWindow({ scenarioId, team, draft, rows, order, approval, close }: WindowProps) {
  const [was] = useState(rows);
  const [values, setValues] = useState<Record<string, Choice>>(
    () => Object.fromEntries(Object.entries(rows).map(([id, r]) => [id, pick(r)])));
  const qc = useQueryClient();
  const { message } = App.useApp();
  const ids = Object.keys(was).filter(id => was[id].status !== 'legacy')
    .sort((a, b) => order.indexOf(a) - order.indexOf(b));
  const changed = Object.keys(rows).length !== Object.keys(was).length
    || ids.some(id => rows[id]?.version !== was[id].version);
  const bodies = changed ? [] : ids.flatMap(id => {
    const body = payload(values[id], was[id]);
    return body ? [[id, body] as const] : [];
  });
  const bad = !changed && ids.some(id => invalid(values[id], rows[id]));
  const save = useMutation({
    mutationFn: async () => {
      for (const [id, body] of bodies) await putResult(scenarioId, id, team, draft, was[id].version, body);
      if (!approval) return;
      const fresh = bodies.length ? await api.get<Results>(`/planning/scenarios/${scenarioId}/results`) : rows;
      approval.submit(Object.fromEntries(Object.entries(fresh).map(([id, r]) => [id, r.version])) as Versions);
    },
    onSuccess: () => {
      if (bodies.length) message.success(draft ? 'Результаты сохранены' : 'Результаты сохранены. План и часы не изменились');
      close();
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: resultsKey(scenarioId) });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
    },
  });
  return <Modal open onCancel={close} width={760} onOk={() => save.mutate()} confirmLoading={save.isPending}
    title={approval ? 'Утвердить результаты квартала?' : 'Результаты квартала'}
    okText={approval ? 'Утвердить' : 'Сохранить'} cancelText={approval ? 'Вернуться к плану' : 'Отмена'}
    okButtonProps={{ disabled: changed || bad || (!approval && !bodies.length) }}>
    <Space orientation="vertical" size={10} style={{ width: '100%' }}>
      {approval?.note && <div>{approval.note}</div>}
      <div>{team} · до {date(Object.values(was)[0]?.end ?? '')} включительно. «Только работы» сохраняет часы без обязательства
        по сдаче. «Сдать в квартале» — команда обещает закрыть отмеченные этапы до конца квартала.</div>
      <ResultTotals rows={draft ? preview(ids.map(id => values[id])) : Object.values(rows)} draft={draft} />
      <div style={{ maxHeight: '55vh', overflowY: 'auto', paddingRight: 6 }}>
        {ids.filter(id => rows[id]).map(id => <div key={id} style={{ borderTop: '1px solid var(--hairline, #78869940)', padding: '10px 0' }}>
          <div style={{ marginBottom: 6 }}><b>{was[id].key} · {was[id].title}</b></div>
          <ResultFields compact row={rows[id]} was={was[id]} value={values[id]} draft={draft}
            onChange={value => setValues(all => ({ ...all, [id]: value }))} />
        </div>)}
      </div>
      {(changed || save.isError) && <Alert type="error"
        title={changed ? 'Результаты изменились. Откройте окно заново.' : `${save.error?.message}. Откройте окно заново.`} />}
    </Space>
  </Modal>;
}

export function ScenarioResults({ p }: { p: PlanningPageState }) {
  const [open, setOpen] = useState(false);
  const { data: rows, error } = p.quarterResults;
  const draft = p.isDraft;
  const team = p.scenario?.team;
  const items = Object.values(rows ?? {});
  const hidden = (!rows && !draft) || (rows && items.every(r => r.status === 'legacy'));
  const close = () => { setOpen(false); p.setApproval(null); };
  return <>
    {error ? <Alert type="warning" title={error.message} /> : !hidden &&
      <div style={{ padding: '10px 16px', display: 'flex', flexWrap: 'wrap', gap: '6px 20px', alignItems: 'center' }}>
        <strong>Результаты квартала</strong>
        {rows ? <ResultTotals rows={items} draft={draft} /> : <Spin size="small" />}
        {rows && <Button size="small" onClick={() => setOpen(true)}
          title="Все проекты сценария одним списком">{draft ? 'Отметить сдачу' : 'По проектам'}</Button>}
      </div>}
    {(open || p.approval) && rows && p.scenarioId && team &&
      <ResultsWindow scenarioId={p.scenarioId} team={team} draft={draft} rows={rows} approval={p.approval} close={close}
        order={p.orderedAllocations?.map(a => a.id) ?? []} />}
  </>;
}

type Props = { scenarioId: string; allocId: string; draft: boolean; team: string; row: QuarterResult };

type ResultButtonProps = Omit<Props, 'row'> & {
  row?: QuarterResult;
  linksOnly?: boolean;
  error?: Error | null;
};

export function ResultButton({ linksOnly, row, error, ...props }: ResultButtonProps) {
  const [open, setOpen] = useState(false);
  const { draft } = props;
  if (row?.status === 'legacy' || (!draft && !row)) return null;
  const canLink = row?.options.some(e => !row.ids.includes(e.id));
  let label = 'Результат';
  if (row && linksOnly) label = canLink || !row.total ? 'Связать этап' : `Связи этапов · ${row.total}`;
  else if (row && !draft) label = row.mode === 'deliver' && !row.total && canLink ? 'Связать этап' : `Итог · ${resultLabel(row)}`;
  else if (row?.mode === 'deliver') label = `Результат · ${resultLabel(row, true)}`;
  const close = () => setOpen(false);
  return <span onClick={e => e.stopPropagation()} onPointerDown={e => e.stopPropagation()}>
    <Button size="small" aria-label={label} onClick={() => setOpen(true)}
      type={linksOnly ? 'default' : 'link'} icon={linksOnly ? undefined : <FlagOutlined />}
      title={row ? `${draft ? 'Результат квартала' : 'Утверждённый результат'} · ${props.team} · ${resultLabel(row, draft)}` : 'Результат квартала'}
      style={row?.status === 'unconfirmed' ? WARN : undefined}>
      {label}
    </Button>
    {open && (row ? <Editor {...props} row={row} close={close} /> :
      <Modal open onCancel={close} title="Результат квартала" footer={null} width={600}>
        {error ? <Alert type="error" title={error.message} /> : <Space><Spin size="small" />Загружаем результат…</Space>}
      </Modal>)}
  </span>;
}

function Editor({ scenarioId, team, allocId, draft, row, close }: Props & { close: () => void }) {
  // При серверном обновлении не затираем локальный ввод и версию открытого окна.
  const [was] = useState(row);
  const [value, setValue] = useState(pick(row));
  const qc = useQueryClient();
  const { message } = App.useApp();
  const changed = was.version !== row.version;
  const body = payload(value, was);
  const save = useMutation({
    mutationFn: () => putResult(scenarioId, allocId, team, draft, was.version, body!),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: resultsKey(scenarioId) });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      message.success(draft ? 'Результат сохранён' : 'Результат сохранён. План и часы не изменились');
      close();
    },
    onError: () => qc.invalidateQueries({ queryKey: resultsKey(scenarioId) }),
  });
  const editable = draft || was.mode === 'work' || row.options.some(e => !was.ids.includes(e.id));
  return <Modal open onCancel={close} title="Результат квартала" width={640} onOk={() => save.mutate()}
    cancelText={editable ? 'Отмена' : 'Закрыть'}
    okText={draft ? 'Сохранить' : was.mode === 'work' ? 'Назначить сдачу' : 'Связать этап'}
    confirmLoading={save.isPending}
    okButtonProps={{ style: editable ? undefined : { display: 'none' }, disabled: changed || !body || invalid(value, row) }}>
    <Space orientation="vertical" size={14} style={{ width: '100%' }}>
      <div><b>{row.key} · {row.title}</b><div>{team} · до {date(row.end)} включительно</div></div>
      <ResultFields row={row} was={was} value={value} onChange={setValue} draft={draft} />
      {(changed || save.isError) && <Alert type="error" title={changed ? 'Результат изменился. Откройте его заново.' : save.error?.message} />}
    </Space>
  </Modal>;
}
