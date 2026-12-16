import { useRef, useState, type ComponentRef } from 'react';
import { DownOutlined, LeftOutlined, RightOutlined } from '@ant-design/icons';
import { Button, Popover, Select, Space } from 'antd';
import { useGlobalPeriod } from '../../hooks/useGlobalPeriod';
import { shiftQuarter } from '../desk/deskPeriod';

const QUARTERS = [[1, 2, 3], [4, 5, 6], [7, 8, 9], [10, 11, 12]];
const MONTH_NAMES = ['янв', 'фев', 'мар', 'апр', 'май', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];

function monthRange(months: number[]) {
  return `${MONTH_NAMES[months[0] - 1]}–${MONTH_NAMES[months[2] - 1]}`;
}

export default function GlobalPeriodPicker() {
  const { period, setPeriod } = useGlobalPeriod();
  const [open, setOpen] = useState(false);
  const trigger = useRef<ComponentRef<typeof Button>>(null);
  const label = `Q${period.quarter} ${period.year}`;
  const months = QUARTERS[period.quarter - 1] ?? [];

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  const quarters = (
    <table className="quarter-picker" aria-label="Квартал и год"
      onKeyDown={event => { if (event.key === 'Escape') close(); }}>
      <thead>
        <tr>
          <th />
          {QUARTERS.map(group => <th key={group[0]} scope="col">{monthRange(group)}</th>)}
        </tr>
      </thead>
      <tbody>
        {[period.year - 1, period.year, period.year + 1].map(year => (
          <tr key={year}>
            <th scope="row">{year}</th>
            {QUARTERS.map((_, index) => {
              const quarter = index + 1;
              const selected = year === period.year && quarter === period.quarter;
              return (
                <td key={quarter}>
                  <Button block type={selected ? 'primary' : 'text'} autoFocus={selected}
                    aria-label={`Q${quarter} ${year}`} aria-pressed={selected}
                    onClick={() => {
                      close();
                      if (!selected || period.month) setPeriod({ year, quarter });
                    }}>
                    Q{quarter}
                  </Button>
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <Space size={6}>
      <Space.Compact>
        <Button icon={<LeftOutlined />} aria-label="Предыдущий квартал" title="Предыдущий квартал"
          onClick={() => setPeriod(shiftQuarter(period, -1))} />
        <Popover trigger="click" placement="bottom" content={quarters} destroyOnHidden
          color="var(--modal-tile-bg)"
          open={open} onOpenChange={setOpen}>
          <Button ref={trigger} aria-label={`Выбрать квартал, ${label}`} aria-expanded={open}
            style={{ minWidth: 106, fontVariantNumeric: 'tabular-nums' }}>
            <span aria-live="polite">{label}</span>
            <DownOutlined style={{ fontSize: 10 }} />
          </Button>
        </Popover>
        <Button icon={<RightOutlined />} aria-label="Следующий квартал" title="Следующий квартал"
          onClick={() => setPeriod(shiftQuarter(period, 1))} />
      </Space.Compact>
      <Select
        aria-label="Месяц квартала"
        style={{ width: 134 }}
        popupMatchSelectWidth={false}
        value={period.month ?? 'all'}
        onChange={(v) => setPeriod({ ...period, month: v === 'all' ? undefined : Number(v) })}
        options={[
          { value: 'all', label: 'Весь квартал' },
          ...months.map(m => ({ value: m, label: MONTH_NAMES[m - 1] })),
        ]}
      />
    </Space>
  );
}
