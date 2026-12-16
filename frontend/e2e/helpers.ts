import { expect, type Locator, type Page } from '@playwright/test';

export const E2E_EMAIL = 'e2e-admin@example.com';
export const E2E_PASSWORD = 'e2etest123';

/** Сессия уже есть (global-setup), остаётся открыть сервис. */
export async function loginAs(page: Page) {
  await page.goto('/');
  await page.locator('.topbar').waitFor();
}

export type BrowserErrorTracker = {
  errors: string[];
};

export function trackBrowserErrors(page: Page): BrowserErrorTracker {
  const tracker: BrowserErrorTracker = { errors: [] };

  page.on('console', (message) => {
    // «Сводка ещё не построена» — обычный ответ пустой базы, а не сбой.
    if (message.type() === 'error' && !message.location().url.includes('/executive/dashboard')) {
      tracker.errors.push(`${message.text()} ${message.location().url}`);
    }
  });

  page.on('pageerror', (error) => {
    tracker.errors.push(error.message);
  });

  return tracker;
}

export async function expectVisible(locator: Locator) {
  await expect(locator).toBeVisible();
}

export async function expectNoBrowserErrors(tracker: BrowserErrorTracker) {
  await expect
    .poll(() => tracker.errors, { timeout: 300 })
    .toEqual([]);
}
