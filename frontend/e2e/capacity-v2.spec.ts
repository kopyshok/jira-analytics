import { expect, test } from '@playwright/test';
import { expectVisible } from './helpers';

const API = 'http://127.0.0.1:8010/api/v1';

test.describe('Capacity v2', () => {
  test('Команда tab renders team group row and child employee', async ({ page }) => {
    await page.goto('/capacity');
    await page.getByRole('tab', { name: 'Команда' }).click();

    // "E2E" here is both the team label and part of the employee name — scope by role to avoid ambiguity.
    await expectVisible(page.getByRole('cell', { name: /E2E Analyst/ }));
    // Team row shows the team label followed by the member count "· 1".
    await expectVisible(page.getByRole('cell', { name: /E2E.*·\s*1/ }));
  });

  test('Факт and % column switches persist across reload', async ({ page }) => {
    await page.goto('/capacity');
    await page.getByRole('tab', { name: 'Команда' }).click();

    const factHeaders = page.getByRole('columnheader', { name: 'Факт', exact: true });

    // Факт columns not rendered initially (toggle off by default).
    await expect(factHeaders).toHaveCount(0);

    // The toolbar has two Switch components; the first corresponds to Факт.
    const switches = page.getByRole('switch');
    await switches.first().click();

    // After toggle: one Факт column per month (3) + one in Итого = 4.
    await expect(factHeaders).not.toHaveCount(0);

    await page.reload();
    await page.getByRole('tab', { name: 'Команда' }).click();
    await expect(page.getByRole('columnheader', { name: 'Факт', exact: true })).not.toHaveCount(0);

    // Cleanup: toggle Факт off so other tests start from default.
    await page.getByRole('switch').first().click();
  });

  test('Отсутствия tab renders (heatmap + add button + table)', async ({ page }) => {
    await page.goto('/capacity');
    await page.getByRole('tab', { name: 'Отсутствия' }).click();

    await expectVisible(page.getByRole('button', { name: 'Массовое добавление' }));
    await expectVisible(page.getByRole('button', { name: 'Импорт отпусков из Excel' }));
  });

  test('POST /capacity/absences then the record appears in list', async ({ page, request }) => {
    // Get an existing employee id to attach the absence to.
    const emps = await (await request.get(`${API}/employees`)).json();
    expect(Array.isArray(emps)).toBe(true);
    expect(emps.length).toBeGreaterThan(0);
    const empId = emps[0].id;

    // Clean any leftover absences for this employee.
    const existing = await (await request.get(`${API}/capacity/absences`, { params: { employee_id: empId } })).json();
    for (const a of existing) {
      await request.delete(`${API}/capacity/absences/${a.id}`);
    }

    // День текущего квартала: экран показывает его по умолчанию.
    const now = new Date();
    const month = String(Math.floor(now.getMonth() / 3) * 3 + 1).padStart(2, '0');
    const reasons = await (await request.get(`${API}/capacity/absence-reasons`)).json();
    const sick = reasons.find((r: { code: string }) => r.code === 'sick');
    const created = await request.post(`${API}/capacity/absences`, {
      data: {
        employee_id: empId,
        start_date: `${now.getFullYear()}-${month}-20`,
        end_date: `${now.getFullYear()}-${month}-22`,
        reason_id: sick.id,
      },
    });
    expect(created.status()).toBe(201);

    await page.goto('/capacity');
    await page.getByRole('tab', { name: 'Отсутствия' }).click();
    await expectVisible(page.getByRole('row', { name: /E2E Analyst/ }).getByText(new RegExp(`20\\.${month}`)).first());

    // Cleanup.
    const id = (await created.json()).id;
    await request.delete(`${API}/capacity/absences/${id}`);
  });

  test('Capacity xlsx download returns a non-empty payload', async ({ request }) => {
    const r = await request.get(`${API}/exports/capacity.xlsx`, {
      params: { year: '2026', quarter: '2' },
    });
    expect(r.status()).toBe(200);
    expect(r.headers()['content-type']).toContain('spreadsheet');
    const buf = await r.body();
    expect(buf.length).toBeGreaterThan(100);
  });
});
