import { expect, test } from '@playwright/test';
import { expectNoBrowserErrors, expectVisible, trackBrowserErrors } from './helpers';

test('dashboard loads three widgets', async ({ page }) => {
  const browserErrors = trackBrowserErrors(page);

  await page.goto('/');
  // Все три виджета по заголовкам карточек
  await expectVisible(page.getByText('Проекты квартала', { exact: true }));
  await expectVisible(page.getByText('Нормированные работы', { exact: true }));
  await expectVisible(page.getByText('Ворклоги по категориям задач', { exact: true }));

  await expectNoBrowserErrors(browserErrors);
});

test('quarter is changed from the header', async ({ page }) => {
  const browserErrors = trackBrowserErrors(page);

  await page.goto('/');
  const next = page.getByRole('button', { name: 'Следующий квартал' });
  const period = page.getByRole('button', { name: /^Выбрать квартал/ });
  await expectVisible(period);
  const before = await period.textContent();
  await next.click();
  await expect(period).not.toHaveText(before ?? '');
  await page.getByRole('button', { name: 'Предыдущий квартал' }).click();
  await expect(period).toHaveText(before ?? '');

  await expectNoBrowserErrors(browserErrors);
});
