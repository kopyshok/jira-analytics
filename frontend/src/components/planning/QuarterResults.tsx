import { useState } from 'react';
import { Alert, App, Button, Checkbox, Input, Modal, Radio, Space, Spin, Tag } from 'antd';
import { FlagOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '../../api/client';
import type { QuarterResult } from '../../types/api';
import { ResultTotals } from './QuarterProgress';
import { resultLabel } from '../../utils/quarterProgress';

type Results = Record<string, QuarterResult>;

export function ResultList({ rows, draft }: { rows: Results; draft: boolean }) {
  return <div style={{ maxHeight: '45vh', overflowY: 'auto' }}>
    {Object.values(rows).map(r => <div key={r.key} style={{ borderBottom: '1px solid var(--hairline, #78869940)', padding: '9px 0' }}>
      <b>{r.key} · {r.title}</b>
      <div>{resultLabel(r, draft)}</div>
      {r.options.filter(e => r.ids.includes(e.id)).map(e => <div key={e.id}>{e.key} · {e.title}</div>)}
      {r.goal && <div style={{ overflowWrap: 'anywhere' }}>{r.goal}</div>}
    </div>)}
  </div>;
}

export function ScenarioResults({ rows, draft, error }: { rows?: Results; draft: boolean; error?: Error | null }) {
  if (error) return <Alert type="warning" title={error.message} />;
  const items = Object.values(rows ?? {});
  if ((!rows && !draft) || (rows && items.every(r => r.status === 'legacy'))) return null;
  return <div style={{ padding: '10px 16px', display: 'flex', flexWrap: 'wrap', gap: '6px 20px', alignItems: 'center' }}>
    <strong>Результаты квартала</strong>
    {rows ? <ResultTotals rows={items} draft={draft} /> : <Spin size="small" />}
  </div>;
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
  if (row && linksOnly) label = canLink || !row.total ? 'Связать Delivery' : `Связи Delivery · ${row.total}`;
  else if (row && !draft) label = row.mode === 'deliver' && !row.total && canLink ? 'Связать Delivery' : `Итог · ${resultLabel(row)}`;
  else if (row?.mode === 'deliver') label = `Результат · ${resultLabel(row, true)}`;
  const close = () => setOpen(false);
  return <span onClick={e => e.stopPropagation()} onPointerDown={e => e.stopPropagation()}>
    <Button size="small" aria-label={label} onClick={() => setOpen(true)}
      type={linksOnly ? 'default' : 'link'} icon={linksOnly ? undefined : <FlagOutlined />}
      title={row ? `${draft ? 'Результат квартала' : 'Утверждённый результат'} · ${props.team} · ${resultLabel(row, draft)}` : 'Результат квартала'}
      style={row?.status === 'unconfirmed' ? { color: 'var(--ink-warn, #ffc65c)' } : undefined}>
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
  const [initial] = useState(row);
  const [mode, setMode] = useState(initial.mode);
  const [goal, setGoal] = useState(initial.goal);
  const [ids, setIds] = useState(initial.ids);
  const qc = useQueryClient();
  const { message } = App.useApp();
  const deliver = mode === 'deliver';
  const date = (d: string) => d.split('-').reverse().join('.');
  const changed = initial.version !== row.version;
  const missing = ids.filter(id => !row.options.some(o => o.id === id));
  const save = useMutation({
    mutationFn: () => api.put(`/planning/scenarios/${scenarioId}/results/${allocId}`, {
      team, approved: !draft, version: initial.version, mode, goal: deliver ? goal.trim() : '', ids: deliver ? ids : [],
    }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['planning', 'results', scenarioId] });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      message.success(draft ? 'Результат сохранён' : 'Связи сохранены. План и часы не изменились');
      close();
    },
    onError: () => qc.invalidateQueries({ queryKey: ['planning', 'results', scenarioId] }),
  });
  const editable = draft || (deliver && row.options.some(e => !initial.ids.includes(e.id)));
  return <Modal open onCancel={close} title="Результат квартала" width={600} onOk={() => save.mutate()}
    cancelText={editable ? 'Отмена' : 'Закрыть'} okText={draft ? 'Сохранить' : 'Связать Delivery'}
    confirmLoading={save.isPending}
    okButtonProps={{ style: editable ? undefined : { display: 'none' },
      disabled: changed || (deliver && ((!goal.trim() && !ids.length) || !!missing.length)) || (!draft && ids.length === initial.ids.length) }}>
    <Space orientation="vertical" size={14} style={{ width: '100%' }}>
      <div><b>{row.key} · {row.title}</b><div>{team} · до {date(row.end)} включительно</div></div>
      {draft ? <Radio.Group optionType="button" buttonStyle="solid" value={mode}
        options={[{ value: 'deliver', label: 'Сдать в квартале' }, { value: 'work', label: 'Только работы' }]}
        onChange={e => setMode(e.target.value)} /> : <Tag>{resultLabel(row)}</Tag>}
      {!deliver ? <div>Часы остаются в плане команды. Сдача в этом квартале не требуется.</div> : <>
        {draft ? <label>{ids.length ? 'Что будет готово к концу квартала (необязательно)' : 'Что будет готово к концу квартала'}
          <Input.TextArea value={goal} maxLength={500} autoSize={{ minRows: 2, maxRows: 5 }}
            placeholder="Например, бухгалтер видит расхождения по оплатам за день" onChange={e => setGoal(e.target.value)} />
        </label> : initial.goal && <div style={{ overflowWrap: 'anywhere' }}>{initial.goal}</div>}
        {editable && <div>{draft ? 'Выберите Delivery команды, необходимые для сдачи, или опишите результат.' :
          'Можно добавить Delivery без изменения часов. Для сдачи нужны все отмеченные эпики. Снять связь можно только в черновике.'}</div>}
        {row.options.map(e => <div key={e.id}>
          <Checkbox checked={ids.includes(e.id)} disabled={!draft && initial.ids.includes(e.id)}
            onChange={ev => setIds(ev.target.checked ? [...ids, e.id] : ids.filter(id => id !== e.id))}>
            <b>{e.key}</b> · {e.title}
          </Checkbox>
          <div style={{ paddingLeft: 24, fontSize: 12 }}>{e.closed ?
            `${e.done ? 'Сдано' : 'Позже срока'} · ${date(e.closed)}` : e.status}</div>
        </div>)}
        {!!missing.length && <Alert type="warning" title="Связанный эпик отменён или больше не относится к Delivery команды."
          description={draft ? <Button onClick={() => setIds(ids.filter(id => !missing.includes(id)))}>Убрать недоступные связи</Button> :
            'Проверьте этапы в целевых задачах или верните сценарий в черновик.'} />}
        {!ids.length && <Alert type="warning" showIcon
          title={draft ? 'Можно утвердить без Delivery' : 'Сдача пока не подтверждена'}
          description="После создания эпика и синхронизации привяжите его здесь. Без связи обязательство останется в плане, но сдача не засчитается." />}
      </>}
      {(changed || save.isError) && <Alert type="error" title={changed ? 'Результат изменился. Откройте его заново.' : save.error?.message} />}
    </Space>
  </Modal>;
}
