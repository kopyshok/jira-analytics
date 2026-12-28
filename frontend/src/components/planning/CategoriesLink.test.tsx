// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import CategoriesLink from './CategoriesLink';
import { getHiddenSections } from '../../api/uiConfig';

vi.mock('../../api/uiConfig', () => ({ getHiddenSections: vi.fn(async () => ({ keys: [] })) }));
afterEach(cleanup);

const show = (onRowClick = vi.fn()) => render(
  <MemoryRouter><QueryClientProvider client={new QueryClient()}>
    <div onClick={onRowClick}><CategoriesLink issueKey="P-1" /></div>
  </QueryClientProvider></MemoryRouter>,
);

it('ведёт в разбор задач с ключом и не переключает галочку строки', () => {
  const onRowClick = vi.fn();
  show(onRowClick);
  const link = screen.getByRole('link', { name: 'Открыть P-1 в разборе задач' });
  expect(link.getAttribute('href')).toBe('/categories?q=P-1');
  fireEvent.click(link);
  expect(onRowClick).not.toHaveBeenCalled();
});

it('раздел скрыт в настройках видимости — значка нет', async () => {
  vi.mocked(getHiddenSections).mockResolvedValueOnce({ keys: ['/categories'] });
  show();
  await waitFor(() => expect(screen.queryByRole('link')).toBeNull());
});
