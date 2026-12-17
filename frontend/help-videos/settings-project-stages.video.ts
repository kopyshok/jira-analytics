// Ролик «Как настроить этапы проектов»: Настройки (демо-администратор) → «Этапы проектов» →
// маски Discovery и Delivery для команды → преданализ отдельно или в проекте → «Сохранить»:
// сколько эпиков найдено → тип этапа проставлен в «Целевых задачах». В afterAll правила очищены.
import { expect, test } from '@playwright/test';
import { ADMIN_STATE } from './admin.ts';
import { Director } from './director.ts';
import { Prep } from './scenario-prep.ts';

test.use({ storageState: ADMIN_STATE });

const TEAM = 'Команда Альфа';

test.beforeAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo, ADMIN_STATE);
  await prep.header(TEAM, 2026, 4);
  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo, ADMIN_STATE);
  await prep.call('PUT', `/settings/stage-rules?team=${encodeURIComponent(TEAM)}`, { discovery: '', delivery: '', include_research: false });
  await prep.header(TEAM, 2026, 3);
  await prep.close();
});

test('settings-project-stages', async ({ page }) => {
  const d = new Director(page);
  await d.install();
  await d.open('/settings#stage-rules', 'Как настроить этапы проектов');
  const card = page.locator('.ant-card', { hasText: 'Этапы проектов' }).first();
  const row = card.locator('tbody tr.ant-table-row', { hasText: TEAM }).first();
  await expect(row).toBeVisible({ timeout: 20_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(900);

  await d.caption('Сервис может сам отличать проработку от реализации по ключу эпика');
  await d.show(card.locator('.ant-table'));
  await d.pause(500);
  await d.type(card.getByPlaceholder('Поиск по названию команды'), 'Альфа', 'Найдите свою команду');
  await expect(row).toBeVisible();

  await d.type(row.getByLabel(`Discovery · ${TEAM}`), 'PRH-*', 'Discovery — маска ключа эпиков проработки');
  await d.caption('Звёздочка заменяет любой номер');
  await d.pause(500);
  await d.type(row.getByLabel(`Delivery · ${TEAM}`), 'PRE-*, PRF-*', 'Delivery — эпики реализации. Несколько масок — через запятую');
  await d.waitVoice();

  const research = row.locator('.ant-select');
  await d.caption('Преданализ можно считать отдельно или внутри проекта');
  await d.show(research);
  await d.waitVoice();
  await d.click(card.getByText('Как учитывается преданализ'), 'Чем они отличаются — в подсказке на примере');
  await d.show(card.locator('details p').first());
  await d.pause(700);
  await d.waitVoice();
  await d.click(research);
  await d.click(page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: 'В проекте' }), 'Выберите, как принято в вашей команде');

  await d.click(row.getByRole('button', { name: 'Сохранить' }), 'Сохраните строку команды');
  const message = page.locator('.ant-message').getByText(/По маскам найдено эпиков/);
  await expect(message).toBeVisible({ timeout: 30_000 });
  await d.caption('Сервис сразу скажет, сколько эпиков подошло');
  await d.show(message);
  await d.waitVoice();

  await d.click(page.locator('.side-item', { hasText: 'Целевые задачи' }), 'Проверьте результат в «Целевых задачах»');
  await d.click(page.locator('[data-tour="backlog-tabs"] .ant-tabs-tab', { hasText: 'Бэклог' }));
  const pane = page.locator('[data-tour="backlog-tabs"] .ant-tabs-tabpane-active');
  await expect(pane.locator('tbody tr.ant-table-row').first()).toBeVisible({ timeout: 20_000 });
  const kind = pane.locator('.backlog-kind', { hasText: 'Delivery' }).first();
  if (!(await kind.isVisible())) await d.click(page.getByRole('button', { name: 'Развернуть все' }));
  await expect(kind).toBeVisible({ timeout: 15_000 });
  await d.pause(1500); // шапка вкладки дорисовывается и сдвигает таблицу
  await kind.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await d.caption('Типы этапов уже проставлены. Ручной выбор правила не меняют');
  await d.show(kind);
  await d.pause(900);
  await d.waitVoice();

  await d.caption('Готово', 2200);
  await d.save('settings-project-stages');
});
