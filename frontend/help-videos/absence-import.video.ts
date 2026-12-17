// Ролик «Как загрузить отпуска из Excel»: «Ресурсы» → «Отсутствия» → «Импорт отпусков из Excel» →
// файл с графиком → столбцы подобраны по заголовкам → «Проверить строки» → одну фамилию с опиской
// сопоставили вручную → «Добавить» → отпуска в таблице и на карте.
// Файл — help-videos/fixtures/otpuska.xlsx: вымышленные сотрудники демо-команды, отпуска 2027 года.
import { expect, test } from '@playwright/test';
import { fileURLToPath } from 'node:url';
import { Director } from './director.ts';
import { Prep } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
const FILE = fileURLToPath(new URL('./fixtures/otpuska.xlsx', import.meta.url));
/** В файле фамилия с опиской — сотрудника выбирают вручную. */
const MISPRINT = 'Барсукава Таисия';
const PERSON = 'Барсукова Таисия';

interface Absence { id: string; start_date: string }

// Системное поле выбора файла подписано языком браузера.
test.use({ channel: 'chromium', launchOptions: { args: ['--lang=ru'] } });

test.beforeAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  await prep.header(TEAM, 2027, 1);
  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  const all = await prep.call<Absence[]>('GET', '/capacity/absences');
  for (const a of all) {
    if (['2027-01-18', '2027-02-08', '2027-03-01', '2027-03-15'].includes(a.start_date)) {
      await prep.call('DELETE', `/capacity/absences/${a.id}`);
    }
  }
  await prep.header(TEAM, 2026, 3);
  await prep.close();
});

test('absence-import', async ({ page }) => {
  const d = new Director(page);
  await d.install();
  await d.open('/capacity', 'Как загрузить отпуска из Excel');
  await expect(page.locator('[data-tour="capacity-team-table"] tbody tr.ant-table-row').first()).toBeVisible({ timeout: 20_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(1000);

  await d.click(page.locator('[data-tour="capacity-tab-absences"]'), 'В «Ресурсах» откройте вкладку «Отсутствия»');
  await d.click(page.getByRole('button', { name: 'Импорт отпусков из Excel' }), 'График отпусков уже есть в файле? Нажмите «Импорт»');
  const modal = page.locator('.ant-modal', { hasText: 'Импорт отпусков из Excel' });
  await expect(modal).toBeVisible();
  await d.caption('Команда и вид отсутствия уже подставлены');
  await d.show(modal.locator('.ant-select').nth(0), modal.locator('.ant-select').nth(1));
  await d.pause(500);

  const input = modal.locator('input[type=file]');
  await d.caption('Выберите файл. В нём — сотрудник, первый и последний день отпуска');
  await d.point(input);
  await d.waitVoice();
  await input.setInputFiles(FILE);
  const check = modal.getByRole('button', { name: 'Проверить строки' });
  await expect(check).toBeEnabled({ timeout: 15_000 });
  await page.mouse.move(700, 120);
  await d.pause(600);
  await d.caption('Сервис сам нашёл нужные столбцы. Проверьте, что они верные');
  await d.show(modal.locator('label', { hasText: 'Сотрудник' }), modal.locator('label', { hasText: 'Последний день' }));
  await d.waitVoice();
  await d.click(check, 'Нажмите «Проверить строки»');

  const rows = modal.locator('tbody tr.ant-table-row');
  await expect(rows).toHaveCount(4);
  await page.mouse.move(700, 120);
  await d.caption('«Готово» — строка подходит, её можно добавлять');
  await d.show(rows.first());
  await d.pause(500);
  const bad = rows.filter({ hasText: MISPRINT });
  await d.caption('А здесь фамилия с опиской — сотрудник не найден');
  await d.show(bad);
  await d.waitVoice();
  await d.click(bad.locator('.ant-select'), 'Выберите его из списка');
  await d.click(page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: PERSON }));
  await expect(bad.getByText('Готово')).toBeVisible();
  await page.mouse.move(700, 120);
  await d.pause(600);
  await d.click(modal.getByRole('button', { name: 'Добавить · 4' }), 'Все строки готовы — добавьте отпуска');
  await expect(modal).toBeHidden({ timeout: 15_000 });
  const notice = page.locator('.ant-notification-notice', { hasText: 'Добавлено отпусков' });
  await expect(notice).toBeVisible();
  await d.show(notice);
  await d.waitVoice();
  await page.mouse.move(700, 160);

  const tag = page.locator('[data-tour="capacity-absence-table"] .ant-tag', { hasText: '18.01' }).first();
  await expect(tag).toBeVisible({ timeout: 10_000 });
  await d.caption('Отпуска уже в таблице команды');
  await d.show(page.locator('[data-tour="capacity-absence-table"] .ant-table'));
  await d.pause(900);
  const heatmap = page.locator('[data-tour="capacity-absence-heatmap"]');
  await heatmap.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  await d.pause(800);
  await d.caption('И по дням на карте. Планы учтут их при расчёте');
  await d.show(heatmap);
  await d.pause(900);
  await d.waitVoice();

  await d.caption('Готово', 2200);
  await d.save('absence-import');
});
