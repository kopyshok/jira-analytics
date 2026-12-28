import { useState } from 'react';
import { App, Button, Modal, Popconfirm, Spin, Tooltip } from 'antd';
import { DARK_THEME } from '../../utils/constants';
import { useAppTheme } from '../../contexts/ThemeContext';
import { useHoursBalanceDetail, useSetPaidDay } from '../../hooks/useHoursBalance';
import type { HoursBalanceDailyEntry } from '../../types/api';
import BalanceResetModal from './BalanceResetModal';

interface Props {
  employeeId: string | null;
  onClose: () => void;
}

const WEEKDAY_LABELS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];

const MONTH_NAMES_RU = [
  'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
  'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь',
];

// В светлой теме — читаемые смысловые цвета (glass.css), в тёмной — прежние.
function balanceColor(b: number): string {
  if (b > 1) return 'var(--ink-bad, #ff4d4f)';
  if (b < -1) return 'var(--ink-warn, #faad14)';
  return 'var(--dim-text, #8aa0c0)';
}

// Часы в overlay ячейки: с 1 знаком после запятой если есть дробь, иначе целое.
// Сумма округлений ≠ округление суммы — поэтому overlay должен отражать точную величину.
function formatDay(iso: string): string {
  return iso.slice(0, 10).split('-').reverse().join('.');
}

function formatDelta(d: number): string {
  const rounded = Math.round(d * 10) / 10;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

type DayStyle = { bg: string; border: string; tone: string };

const DAY_PALETTE_DARK: Record<string, DayStyle> = {
  overtime: { bg: '#3d1b1d', border: '#ff4d4f', tone: '#ff7875' },
  paid:     { bg: '#12353a', border: '#13c2c2', tone: '#5cdbd3' },
  skip:     { bg: '#2a2f42', border: '#6e7a99', tone: 'var(--text-muted, #a4b8d8)' },
  norm:     { bg: '#1d3d22', border: '#52c41a', tone: '#52c41a' },
  absence:  { bg: '#3b3155', border: '#6e5fb0', tone: '#b39ddb' },
  holiday:  { bg: '#162a4a', border: 'transparent', tone: '#8faec8' },
};

const DAY_PALETTE_LIGHT: Record<string, DayStyle> = {
  overtime: { bg: '#fbd5d3', border: '#e05647', tone: '#a8281d' },
  paid:     { bg: '#cfeeed', border: '#13a8a8', tone: '#075e5d' },
  skip:     { bg: '#dde3ee', border: '#7a8298', tone: '#3f4860' },
  norm:     { bg: '#d3eed7', border: '#1f9e6f', tone: '#0e6646' },
  absence:  { bg: '#e8dcf2', border: '#7c5db0', tone: '#4c3074' },
  holiday:  { bg: '#c8d2e0', border: 'transparent', tone: '#3f4860' },
};

function dayBg(kind: string, isLight: boolean): DayStyle {
  const pool = isLight ? DAY_PALETTE_LIGHT : DAY_PALETTE_DARK;
  return pool[kind] ?? pool.holiday;
}

function MonthCalendar({
  year,
  month,
  days,
  isLight,
  onTogglePaid,
}: {
  year: number;
  month: number;
  days: HoursBalanceDailyEntry[];
  isLight: boolean;
  onTogglePaid: (day: string, paid: boolean) => void;
}) {
  const monthDays = days.filter((d) => {
    const dt = new Date(d.day);
    return dt.getFullYear() === year && dt.getMonth() + 1 === month;
  });
  const firstDay = new Date(year, month - 1, 1);
  const lastDay = new Date(year, month, 0);
  const startWeekday = (firstDay.getDay() + 6) % 7; // 0=Пн
  const cells: (HoursBalanceDailyEntry | null)[] = [];
  for (let i = 0; i < startWeekday; i++) cells.push(null);
  for (let d = 1; d <= lastDay.getDate(); d++) {
    const dateStr = `${year}-${String(month).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
    cells.push(monthDays.find((x) => x.day === dateStr) ?? {
      day: dateStr, norm: 0, fact: 0, delta: 0, kind: 'holiday', absence_label: null,
    });
  }
  const balance = monthDays.reduce((s, x) => s + x.delta, 0);

  return (
    <div style={{ background: 'var(--mini-tile-bg, #143258)', padding: 12, borderRadius: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
        <div style={{ color: DARK_THEME.textPrimary, fontSize: 13, fontWeight: 600 }}>
          {MONTH_NAMES_RU[month - 1]}
        </div>
        <div style={{
          fontSize: 11, padding: '2px 6px', borderRadius: 4,
          color: balanceColor(balance), background: 'var(--faint-fill, rgba(255,255,255,.05))',
        }}>
          {balance > 0 ? '+' : ''}{Math.round(balance)}ч
        </div>
      </div>
      <div style={{
        display: 'grid', gridTemplateColumns: 'repeat(7, 1fr)',
        gap: 2, fontSize: 9, color: DARK_THEME.textMuted, marginBottom: 4,
      }}>
        {WEEKDAY_LABELS.map((w) => (
          <div key={w} style={{ textAlign: 'center' }}>{w}</div>
        ))}
      </div>
      <div style={{
        display: 'grid', gridTemplateColumns: 'repeat(7, 1fr)',
        gap: 2,
      }}>
        {cells.map((c, i) => {
          if (!c) return <div key={i} style={{ height: 24 }} />;
          const { bg, border, tone } = dayBg(c.kind, isLight);
          const overlayColor = isLight ? '#1a1f2c' : '#fff';
          const base = c.kind === 'absence'
            ? c.absence_label ?? 'Отсутствие'
            : `Норма ${c.norm}ч / Факт ${c.fact}ч / ${c.delta > 0 ? '+' : ''}${c.delta}ч`;
          const paidHours = c.paid_hours ?? 0;
          // Переработка дня может быть меньше отклонения: разнесённые часы управления
          // в баланс идут, переработкой не считаются.
          const over = c.overtime_hours ?? c.delta;
          let tip = c.kind === 'overtime' && c.absence_label
            ? `${c.absence_label} · работал ${c.fact}ч / +${c.delta}ч`
            : base;
          if (c.kind === 'overtime' && over < c.delta) tip += ` · из них переработка +${formatDelta(over)}ч`;
          if (c.kind === 'paid') {
            tip = `Оплачено · ${c.absence_label ? `${c.absence_label} · ` : ''}`
              + `Норма ${c.norm}ч / Факт ${c.fact}ч / +${formatDelta(paidHours)}ч не в балансе`
              + (c.paid_by ? ` · отметил(а) ${c.paid_by}` : '')
              + (c.paid_at ? ` ${formatDay(c.paid_at)}` : '');
          }
          // Отметка стоит, а переработки уже нет (часы поправили) — её видно и можно снять.
          const staleMark = c.kind !== 'paid' && !!c.paid_at;
          if (staleMark) tip += ' · стоит отметка «оплачено», переработки нет';
          // Переработку дня можно отметить оплаченной, оплаченную — вернуть в баланс.
          const clickable = c.kind === 'overtime' || c.kind === 'paid' || staleMark;
          const cell = (
            <Tooltip key={i} title={tip}>
              <div
                data-testid="balance-calendar-day"
                data-day={c.day}
                {...(clickable ? {
                  role: 'button',
                  tabIndex: 0,
                  onKeyDown: (e: React.KeyboardEvent<HTMLDivElement>) => {
                    if (e.key !== 'Enter' && e.key !== ' ') return;
                    e.preventDefault(); // пробел не должен прокручивать окно
                    e.currentTarget.click();
                  },
                } : {})}
                style={{
                height: 24, background: bg,
                border: `1px solid ${border}`, borderRadius: 3,
                fontSize: 9, color: tone,
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                position: 'relative',
                cursor: clickable ? 'pointer' : undefined,
              }}>
                {new Date(c.day).getDate()}
                {c.kind === 'paid' && (
                  <span style={{
                    position: 'absolute', bottom: 1, right: 2,
                    fontSize: 7, color: overlayColor, fontWeight: 700,
                  }}>✓</span>
                )}
                {staleMark && (
                  <span style={{
                    position: 'absolute', top: 0, right: 2,
                    fontSize: 7, color: overlayColor, fontWeight: 700,
                  }}>✓</span>
                )}
                {c.kind === 'overtime' && (
                  <span style={{
                    position: 'absolute', bottom: 1, right: 2,
                    fontSize: 7, color: overlayColor, fontWeight: 700,
                  }}>+{formatDelta(over)}</span>
                )}
                {c.kind === 'skip' && (
                  <span style={{
                    position: 'absolute', bottom: 1, right: 2,
                    fontSize: 7, color: overlayColor, fontWeight: 700,
                  }}>{formatDelta(c.delta)}</span>
                )}
              </div>
            </Tooltip>
          );
          if (!clickable) return cell;
          const paid = c.kind === 'paid' || staleMark;
          return (
            <Popconfirm
              key={i}
              // Подсказка дня всплывает сверху — подтверждение снизу, чтобы не перекрывались.
              placement="bottom"
              title={paid ? 'Снять отметку «оплачено»?' : 'Отметить переработку оплаченной?'}
              description={staleMark
                ? `Переработки за ${formatDay(c.day)} сейчас нет — отметка ни на что не влияет.`
                : paid
                ? `+${formatDelta(paidHours)}ч за ${formatDay(c.day)} вернутся в баланс.`
                : `+${formatDelta(over)}ч за ${formatDay(c.day)} перестанут учитываться в балансе.`}
              okText={paid ? 'Снять отметку' : 'Оплачено'}
              cancelText="Отмена"
              onConfirm={() => onTogglePaid(c.day, !paid)}
            >
              {cell}
            </Popconfirm>
          );
        })}
      </div>
    </div>
  );
}

function KpiTile({
  label, value, caption, color,
}: {
  label: string; value: string; caption: string; color: string;
}) {
  return (
    <div style={{
      background: 'var(--mini-tile-bg, #143258)', border: `1px solid ${DARK_THEME.border}`, borderRadius: 10, padding: 16,
    }}>
      <div style={{ fontSize: 12, color: DARK_THEME.textMuted, marginBottom: 4 }}>
        {label}
      </div>
      <div style={{ fontSize: 28, fontWeight: 700, color }}>{value}</div>
      {caption && (
        <div style={{ fontSize: 11, color: DARK_THEME.textMuted, marginTop: 4 }}>
          {caption}
        </div>
      )}
    </div>
  );
}

export default function HoursBalanceModal({ employeeId, onClose }: Props) {
  const { data, isLoading } = useHoursBalanceDetail(employeeId);
  const { mode } = useAppTheme();
  const isLight = mode === 'light';
  const { message } = App.useApp();
  const [resetOpen, setResetOpen] = useState(false);
  const setPaid = useSetPaidDay(employeeId);
  const togglePaid = (day: string, paid: boolean) => {
    setPaid.mutate({ day, paid }, {
      onError: () => { message.error('Не удалось сохранить отметку'); },
    });
  };

  return (
    <Modal
      open={employeeId !== null}
      onCancel={onClose}
      width={920}
      footer={null}
      styles={{ body: { padding: 24 } }}
      title={
        data ? (
          <div>
            <div style={{ color: DARK_THEME.textPrimary }}>
              Баланс часов — {data.employee.full_name}
            </div>
            <div style={{ color: DARK_THEME.textMuted, fontSize: 12, fontWeight: 400 }}>
              {data.employee.role_label ?? '—'}
              {data.employee.team_label ? ` · команда ${data.employee.team_label}` : ''}
              {` · с ${data.period.from.split('-').reverse().join('.')}`}
            </div>
          </div>
        ) : 'Загрузка...'
      }
    >
      {isLoading || !data ? (
        <Spin />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {/* KPI tiles */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 12 }}>
            <KpiTile
              label="Баланс"
              value={`${data.kpi.balance_hours > 0 ? '+' : ''}${Math.round(data.kpi.balance_hours)}ч`}
              caption={`за ${data.period.working_days} рабочих дней`}
              color={balanceColor(data.kpi.balance_hours)}
            />
            <KpiTile
              label="Переработки"
              value={`${data.kpi.overtime_days} дн / +${Math.round(data.kpi.overtime_hours)}ч`}
              caption=""
              color="var(--ink-bad, #ff4d4f)"
            />
            <KpiTile
              label="Автоотгулы"
              value={`${data.kpi.skip_days} дн / ${Math.round(data.kpi.skip_hours)}ч`}
              caption=""
              color="var(--dim-text, #a4b8d8)"
            />
            <KpiTile
              label="Оплачено"
              value={`${data.kpi.paid_days ?? 0} дн / ${Math.round(data.kpi.paid_hours ?? 0)}ч`}
              caption="в баланс не входит"
              color="var(--ink-info, #5cdbd3)"
            />
          </div>
          {/* С какой даты идёт счёт и сброс отклонений */}
          <div style={{
            display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap',
            fontSize: 12, color: DARK_THEME.textMuted,
          }}>
            <span>
              Отклонения считаются с {formatDay(data.period.from)}
              {data.reset && (
                <>
                  {' · сброс'}
                  {data.reset.by ? ` поставил(а) ${data.reset.by}` : ''}
                  {data.reset.at ? ` ${formatDay(data.reset.at)}` : ''}
                </>
              )}
            </span>
            <Button size="small" onClick={() => setResetOpen(true)}>
              {data.reset ? 'Изменить дату' : 'Сбросить до даты'}
            </Button>
          </div>
          {/* Monthly strip — wrap, без горизонтального scroll'а */}
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {data.monthly.map((m) => (
              <div key={`${m.year}-${m.month}`} style={{
                flex: '1 1 130px', minWidth: 110, background: 'var(--mini-tile-bg, #143258)',
                padding: 10, borderRadius: 6,
                border: `1px solid ${DARK_THEME.border}`,
              }}>
                <div style={{
                  fontSize: 10, textTransform: 'uppercase',
                  color: DARK_THEME.textMuted, marginBottom: 4,
                }}>{m.label}</div>
                <div style={{
                  fontSize: 18, fontWeight: 700, color: balanceColor(m.balance),
                }}>
                  {m.balance > 0 ? '+' : ''}{Math.round(m.balance)}ч
                </div>
                <div style={{ fontSize: 10, color: DARK_THEME.textMuted, marginTop: 2 }}>
                  {m.overtime_days} / {m.skip_days}
                </div>
              </div>
            ))}
          </div>
          {/* Calendar grid */}
          <div style={{
            display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 12,
          }}>
            {data.monthly.map((m) => (
              <MonthCalendar
                key={`${m.year}-${m.month}`}
                year={m.year}
                month={m.month}
                days={data.days}
                isLight={isLight}
                onTogglePaid={togglePaid}
              />
            ))}
          </div>
          {/* Legend */}
          <div style={{
            display: 'flex', gap: 16, fontSize: 11, color: DARK_THEME.textMuted,
            flexWrap: 'wrap',
          }}>
            {(['norm', 'overtime', 'paid', 'skip', 'absence', 'holiday'] as const).map((k) => {
              const { bg, border } = dayBg(k, isLight);
              const labels: Record<string, string> = {
                norm: 'норма',
                overtime: 'переработка',
                paid: 'оплачено',
                skip: 'автоотгул',
                absence: 'отпуск/больничный',
                holiday: 'выходной/праздник',
              };
              return (
                <span key={k} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                  <span style={{
                    display: 'inline-block', width: 12, height: 12, borderRadius: 2,
                    background: bg,
                    border: border === 'transparent' ? '1px solid rgba(0,0,0,0.08)' : `1px solid ${border}`,
                  }} /> {labels[k]}
                </span>
              );
            })}
          </div>
          <div style={{ fontSize: 11, color: DARK_THEME.textMuted, fontStyle: 'italic' }}>
            Клик по дню переработки — отметить её оплаченной: такие часы в баланс не входят.
            Детали задач — в Jira.
          </div>
          <BalanceResetModal
            open={resetOpen}
            employeeIds={[data.employee.id]}
            whom={`у сотрудника ${data.employee.full_name}`}
            currentDate={data.reset?.date}
            canClear={!!data.reset}
            onClose={() => setResetOpen(false)}
          />
        </div>
      )}
    </Modal>
  );
}
