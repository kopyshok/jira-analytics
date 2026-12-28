import type { CSSProperties, ReactNode } from 'react';
import { CaretDownOutlined, CaretUpOutlined } from '@ant-design/icons';
import { DARK_THEME } from '../../utils/constants';
import type { PlanningPageState } from '../../pages/PlanningPage';

const JUSTIFY = { left: 'flex-start', center: 'center', right: 'flex-end' } as const;
const linkStyle: CSSProperties = {
  padding: 0, border: 'none', background: 'none', font: 'inherit', cursor: 'pointer',
  color: 'var(--accent-text, #00c9c8)', textDecoration: 'underline',
};

/** Заголовок колонки списка сценария: щелчок — по возрастанию, по убыванию, сброс. */
export function SortHead({ p, sortKey, title, align = 'left', style, children }: {
  p: Pick<PlanningPageState, 'sort' | 'toggleSort'>;
  sortKey: string;
  /** Подсказка, если в заголовке значок вместо слова. */
  title?: string;
  align?: keyof typeof JUSTIFY;
  style?: CSSProperties;
  children: ReactNode;
}) {
  const dir = p.sort?.key === sortKey ? p.sort.dir : null;
  return (
    <span
      role="button"
      tabIndex={0}
      className="sc-sort"
      data-sort={dir ?? undefined}
      title={`${title ? title + '. ' : ''}Сортировка: по возрастанию, по убыванию, сброс`}
      onClick={() => p.toggleSort(sortKey)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          p.toggleSort(sortKey);
        }
      }}
      style={{
        display: 'inline-flex', alignItems: 'center', justifyContent: JUSTIFY[align], gap: 4,
        cursor: 'pointer', userSelect: 'none', ...style,
      }}
    >
      {children}
      {dir === 'asc' && <CaretUpOutlined style={{ color: DARK_THEME.cyanPrimary }} />}
      {dir === 'desc' && <CaretDownOutlined style={{ color: DARK_THEME.cyanPrimary }} />}
    </span>
  );
}

/** Строка над списком: по чему отсортировано и как вернуть ручной порядок. */
export function SortNote({ p }: {
  p: Pick<PlanningPageState, 'sort' | 'sortLabel' | 'sortStale' | 'resort' | 'resetSort'>;
}) {
  if (!p.sort) return null;
  return (
    <span className="sc-sort-note" style={{ fontSize: 11, color: DARK_THEME.textMuted }}>
      Сортировка: {p.sortLabel} {p.sort.dir === 'asc' ? '↑' : '↓'}
      {p.sortStale && (
        <> · после правок порядок устарел — <button type="button" style={linkStyle} onClick={p.resort}>пересортировать</button></>
      )}
      {' · '}
      <button type="button" style={linkStyle} onClick={p.resetSort}>сбросить</button>
    </span>
  );
}
