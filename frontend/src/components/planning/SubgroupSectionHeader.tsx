import { useMemo } from 'react';
import { DownOutlined, RightOutlined } from '@ant-design/icons';
import { effectiveEstimate } from '../../utils/allocationEstimates';
import { getRoleInk } from '../../utils/roles';
import { readableInk } from '../../utils/readableColor';
import { OPO_COLOR, foldOpo } from '../../utils/opo';
import { DARK_THEME, FONTS, currentSkin } from '../../utils/constants';
import type { AllocationResponse, Role } from '../../types/api';
import { plural } from '../../utils/plural';

type Props = {
  name: string;
  project?: boolean;
  items: AllocationResponse[];
  rowCount: number;
  includedCount: number;
  collapsed: boolean;
  roles: Role[];
  /** Квартал сценария не раньше отсечки ОПЭ — колонки ОПЭ нет. */
  opoOff?: boolean;
  onToggle: () => void;
};

/** Заголовок секции группы в списке идей: название, счёт идей и часы по ролям. */
export default function SubgroupSectionHeader({ name, project, items, rowCount, includedCount, collapsed, roles, opoOff = false, onToggle }: Props) {
  const totals = useMemo(() => {
    let analyst = 0;
    let dev = 0;
    let qa = 0;
    let opo = 0;
    for (const a of items) {
      if (project && !a.included) continue;
      const raw = effectiveEstimate(a);
      const eff = opoOff ? foldOpo(raw, a.opo_analyst_ratio) : raw;
      analyst += eff.analyst;
      dev += eff.dev;
      qa += eff.qa;
      opo += eff.opo;
    }
    return { analyst, dev, qa, opo, total: analyst + dev + qa + opo };
  }, [items, opoOff, project]);

  const cells: Array<[string, number, string]> = [
    ['АН', totals.analyst, getRoleInk(roles, 'analyst')],
    ['ПР', totals.dev, getRoleInk(roles, 'dev')],
    ['ТС', totals.qa, getRoleInk(roles, 'qa')],
  ];
  // Цвет справочника как цвет текста: в обложке — затемнённый до читаемого на светлом.
  if (!opoOff) cells.push(['ОПЭ', totals.opo, currentSkin() ? readableInk(OPO_COLOR) : OPO_COLOR]);

  return (
    <div
      data-tour="planning-subgroup-section"
      onClick={onToggle}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '7px 14px',
        cursor: 'pointer',
        background: DARK_THEME.darkAccent,
        borderTop: `1px solid ${DARK_THEME.border}`,
        borderBottom: `1px solid ${DARK_THEME.border}`,
        userSelect: 'none',
      }}
    >
      {collapsed ? (
        <RightOutlined style={{ fontSize: 11, color: DARK_THEME.textMuted }} />
      ) : (
        <DownOutlined style={{ fontSize: 11, color: DARK_THEME.textMuted }} />
      )}
      <span style={{ fontSize: 13, fontWeight: 600, color: DARK_THEME.textPrimary }}>{name}</span>
      <span style={{ fontSize: 11, color: DARK_THEME.textHint }}>
        {rowCount} {project ? plural(rowCount, 'этап', 'этапа', 'этапов') : plural(rowCount, 'идея', 'идеи', 'идей')} · включено {includedCount}
      </span>
      <span style={{ flex: 1 }} />
      {cells.map(([label, hours, color]) => (
        <span key={label} style={{ fontSize: 11, color: DARK_THEME.textHint }}>
          {label}{' '}
          <span style={{ fontFamily: FONTS.mono, fontSize: 12, color }}>{project ? hours.toLocaleString('ru') : Math.round(hours)}</span>
        </span>
      ))}
      <span style={{ fontFamily: FONTS.mono, fontSize: 13, color: DARK_THEME.textPrimary, minWidth: 64, textAlign: 'right' }}>
        {(project ? totals.total : Math.round(totals.total)).toLocaleString('ru')} ч
      </span>
    </div>
  );
}
