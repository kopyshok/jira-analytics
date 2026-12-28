import { useMemo, useState, type ReactNode } from 'react';
import { Checkbox, Popconfirm } from 'antd';
import BacklogRoleCell from './BacklogRoleCell';
import { effectiveEstimate } from '../../utils/allocationEstimates';
import { getRoleColor } from '../../utils/roles';
import { rowLeftBorder } from '../../utils/backlogRowStripe';
import { OPO_COLOR, foldOpo } from '../../utils/opo';
import { DARK_THEME, FONTS } from '../../utils/constants';
import type { AllocationResponse, Role } from '../../types/api';

type Props = {
  projectKey: string;
  title: string;
  items: AllocationResponse[];
  roles: Role[];
  opoOff: boolean;
  gridTemplate: string;
  gridGap: number;
  subgroupName?: string;
  onRemove?: () => void;
  people?: ReactNode;
  /** Значок после ключа проекта: переход в разбор задач. */
  keyAction?: ReactNode;
};

/**
 * Проект из версии, утверждённой ещё по этапам: обычная строка проекта, этапы не показываются.
 * Часы — сумма отмеченных этапов. В черновике такие строки сворачиваются в проект на сервере.
 */
export default function ProjectGroupRow({ projectKey, title, items, roles, opoOff, gridTemplate, gridGap, subgroupName, onRemove, people, keyAction }: Props) {
  const [confirming, setConfirming] = useState(false);
  const t = useMemo(() => {
    const sum = { analyst: 0, dev: 0, qa: 0, opo: 0, included: false, priority: items[0]?.priority };
    for (const a of items) {
      if (!a.included) continue;
      const raw = effectiveEstimate(a);
      const e = opoOff ? foldOpo(raw, a.opo_analyst_ratio) : raw;
      sum.analyst += e.analyst; sum.dev += e.dev; sum.qa += e.qa; sum.opo += e.opo; sum.included = true;
    }
    const stages = sum.included ? items.filter(a => a.included) : items;
    const names = (field: 'assignee_display_name' | 'developer_display_name' | 'customer') =>
      [...new Set(stages.map(a => a[field]).filter(Boolean))].join(', ') || '—';
    return { ...sum, total: sum.analyst + sum.dev + sum.qa + sum.opo,
      analystName: names('assignee_display_name'), developer: names('developer_display_name'), customer: names('customer') };
  }, [items, opoOff]);
  const canRemove = !!onRemove && t.included;
  return (
    <div
      data-project-row={projectKey}
      onClick={canRemove ? (event) => {
        // Кнопки подтверждения находятся за пределами строки, но событие доходит до неё через React.
        if (event.currentTarget.contains(event.target as Node)) setConfirming(true);
      } : undefined}
      style={{
        cursor: canRemove ? 'pointer' : 'default',
        display: 'grid', gridTemplateColumns: gridTemplate, columnGap: gridGap, alignItems: 'center',
        padding: '12px 14px', fontSize: 14, borderBottom: `1px solid ${DARK_THEME.border}`,
        background: t.included ? 'var(--row-included-bg, rgba(0,201,200,0.06))' : 'transparent',
        borderLeft: rowLeftBorder(t.included, ''),
        opacity: t.included ? 1 : 'var(--alloc-excluded-opacity, 0.85)',
      }}
    >
      <span />
      {canRemove ? (
        <Popconfirm open={confirming} onOpenChange={setConfirming}
          title={`Убрать ${projectKey} из черновика?`}
          description="Чтобы снова выбрать проект, понадобится вернуть его в бэклог целевых задач."
          okText="Убрать" cancelText="Отмена" onConfirm={onRemove}>
          <span onClick={e => e.stopPropagation()}>
            <Checkbox checked aria-label={`Включить ${projectKey} в сценарий`} />
          </span>
        </Popconfirm>
      ) : <Checkbox checked={t.included} disabled aria-label={`Включить ${projectKey} в сценарий`} />}
      <strong style={{ textAlign: 'center' }}>{t.priority ?? '—'}</strong>
      <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
        <div style={{ fontWeight: 600, color: DARK_THEME.textPrimary }}>
          {title}
        </div>
        <div style={{ fontSize: 11, fontFamily: FONTS.mono, color: DARK_THEME.cyanSecondary }}>{projectKey} {keyAction}</div>
      </div>
      {people ?? [t.analystName, t.developer, subgroupName, t.customer].map((name, i) =>
        name !== undefined && <span key={i} style={{ fontSize: 12, overflowWrap: 'anywhere' }}>{name}</span>,
      )}
      <div style={{ display: 'flex', gap: 4, justifyContent: 'center' }}>
        <BacklogRoleCell label="АН" hours={t.analyst} total={t.total} color={getRoleColor(roles, 'analyst')} />
        <BacklogRoleCell label="ПР" hours={t.dev} total={t.total} color={getRoleColor(roles, 'dev')} />
        <BacklogRoleCell label="ТС" hours={t.qa} total={t.total} color={getRoleColor(roles, 'qa')} />
        {!opoOff && <BacklogRoleCell label="ОПЭ" hours={t.opo} total={t.total} color={OPO_COLOR} />}
      </div>
      <div style={{ textAlign: 'right', fontFamily: FONTS.mono, fontWeight: 600, color: DARK_THEME.textPrimary }}>
        {t.total.toLocaleString('ru')} ч
      </div>
    </div>
  );
}
