import { expect, test } from '@playwright/test';
import { expectNoBrowserErrors, trackBrowserErrors } from './helpers';

const API = `http://127.0.0.1:${process.env.E2E_BACKEND_PORT ?? '8010'}/api/v1`;
const TITLE = 'E2E идея для плана';
const year = new Date().getFullYear();
const quarter = Math.floor(new Date().getMonth() / 3) + 1;

test('идея попадает в бэклог и в сценарий, сценарий выгружается в Excel', async ({ page, request }) => {
  const errors = trackBrowserErrors(page);
  const idea = await request.post(`${API}/backlog`, {
    data: { title: TITLE, team: 'E2E Squad', priority: 1, estimate_analyst_hours: 4, estimate_dev_hours: 8 },
  });
  expect(idea.status()).toBe(201);
  const item = await idea.json();

  await page.goto('/backlog');
  await page.getByRole('tab', { name: /^Бэклог/ }).click();
  await expect(page.getByText(TITLE).first()).toBeVisible();

  const created = await request.post(`${API}/planning/scenarios`, {
    data: { name: 'E2E сценарий', year, quarter, team: 'E2E Squad' },
  });
  expect(created.status()).toBe(201);
  const scenario = await created.json();
  try {
    await page.goto('/planning');
    await expect(page.getByText(TITLE).first()).toBeVisible();
    const box = page.getByRole('checkbox', { name: `Включить ${TITLE} в сценарий` });
    const was = await box.isChecked();
    await box.click();
    await expect(box).toBeChecked({ checked: !was });
    // Отметка сохранилась на сервере, а не только на экране.
    await page.reload();
    await expect(box).toBeChecked({ checked: !was });

    const file = await request.get(`${API}/exports/scenarios/${scenario.id}.xlsx`);
    expect(file.status()).toBe(200);
    expect((await file.body()).length).toBeGreaterThan(100);
    await expectNoBrowserErrors(errors);
  } finally {
    await request.delete(`${API}/planning/scenarios/${scenario.id}`);
    await request.delete(`${API}/backlog/${item.id}`);
  }
});
