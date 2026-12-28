import { renderToStaticMarkup } from 'react-dom/server';
import { expect, it, vi } from 'vitest';
import HoursBalanceWidget from './HoursBalanceWidget';

vi.mock('./useDeskWidget', () => ({
  useDeskWidget: () => ({
    isLoading: false,
    isError: false,
    data: {
      balance_hours: 6,
      since: '2026-01-01',
      days: [
        // сверх нормы только разнесённые часы управления — не переработка
        { date: '2026-12-01', kind: 'norm', delta: 4, overtime: 0 },
        // смешанный день: переработка — только настоящая часть
        { date: '2026-12-02', kind: 'overtime', delta: 5, overtime: 2 },
        { date: '2026-12-03', kind: 'skip', delta: -3, overtime: 0 },
      ],
    },
  }),
}));

it('дни переработки на столе считаются без разнесённых часов управления', () => {
  const html = renderToStaticMarkup(<HoursBalanceWidget token="t" title="Переработка" />);
  expect(html).toContain('1 дн. (+2 ч)');
  expect(html).toContain('1 дн. (−3 ч)');
});
