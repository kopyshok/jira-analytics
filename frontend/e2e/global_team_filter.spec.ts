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
  // Кнопка меняется до ответа сервера: перезагружать страницу можно только после него.
  const saved = page.waitForResponse(r => r.request().method() !== 'GET' && r.url().includes('/teams'));
  await page.getByRole('button', { name: 'Применить' }).click();
  await expect(pill).toContainText('E2E Squad');
  await saved;

  const me = page.waitForResponse(r => r.url().endsWith('/auth/me'));
  await page.reload();
  await me;
  await expect(pill).toContainText('E2E Squad');

  // Остальные проверки рассчитывают на «все команды».
  await pill.click();
  await page.getByRole('button', { name: 'Сбросить' }).click();
  const apply = page.getByRole('button', { name: 'Применить' });
  if (await apply.isVisible()) await apply.click();
  await expect(pill).not.toContainText('E2E Squad');
});
