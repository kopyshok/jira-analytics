import { expect, test } from '@playwright/test';

// Раздел целиком на ИИ, а в проверочной базе ИИ выключен: страница объясняет это, а не падает.
test('тематический отчёт без ИИ показывает понятное сообщение', async ({ page }) => {
  await page.goto('/analytics/work-type-report');
  await expect(page.getByText('Тематический отчёт выключен администратором')).toBeVisible();
});
