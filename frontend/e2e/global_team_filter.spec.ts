import { test, expect } from '@playwright/test';
import { loginAs } from './helpers';

test('global team filter pill appears in header', async ({ page }) => {
  await loginAs(page);
  const pill = page.locator('button:has(.anticon-team)').first();
  await expect(pill).toBeVisible();
});

test('global team filter persists across reload', async ({ page }) => {
  await loginAs(page);
  const pill = page.locator('button:has(.anticon-team)').first();
  await pill.click();
  await page.getByTestId('team-filter-option').filter({ hasText: 'E2E Squad' }).click();
  await page.getByRole('button', { name: 'Применить' }).click();
  await expect(pill).toContainText('E2E Squad');

  await page.reload();
  await expect(pill).toContainText('E2E Squad');

  // Остальные проверки рассчитывают на «все команды».
  await pill.click();
  await page.getByRole('button', { name: 'Сбросить' }).click();
  const apply = page.getByRole('button', { name: 'Применить' });
  if (await apply.isVisible()) await apply.click();
  await expect(pill).not.toContainText('E2E Squad');
});
