// Ролик «Как задать параметры планирования»: «Целевые задачи» → «Бэклог» → шестерёнка проекта →
// длительность и параллельность фаз («К Jira») → часы проекта по всем командам → «Редактировать
// исходные часы»: правка с комментарием, история, «Сбросить к Jira». Вовлечённость фиксируется
// в карточке фазы ресурсного плана (ролик rp-executor).
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';
import { Prep, setNumber } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
/** Проект команды с длительностью и часами из Jira. */
const PROJECT = 'PRH-33058';

let itemId = '';
let original: { duration_dev_days: number | null; parallel_count_dev: number | null } | null = null;

test.beforeAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  await prep.header(TEAM, 2026, 3);
  const rows = await prep.call<{ id: string; jira_key: string | null }[]>('GET', `/backlog?view=active&teams=${encodeURIComponent(TEAM)}`);
  itemId = rows.find((r) => r.jira_key === PROJECT)?.id ?? '';
  expect(itemId, `нет проекта ${PROJECT} в бэклоге`).toBeTruthy();
  original = await prep.call('GET', `/backlog/${itemId}`);
  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  if (!original) return;
  const prep = await Prep.open(playwright, testInfo);
  await prep.call('PATCH', `/backlog/${itemId}`, {
    duration_dev_days: original.duration_dev_days, parallel_count_dev: original.parallel_count_dev,
  });
  await prep.close();
});

test('backlog-planning-params', async ({ page }) => {
  const d = new Director(page);
  await d.install();

  await d.open('/backlog?view=active', 'Как задать параметры планирования');
  const pane = page.locator('[data-tour="backlog-tabs"] .ant-tabs-tabpane-active');
  const row = pane.locator('tbody tr.ant-table-row', { has: page.getByRole('switch', { name: `В план: ${PROJECT}` }) });
  await expect(row).toBeVisible({ timeout: 20_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(1200);

  await row.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await d.click(row.locator('[data-tour="backlog-gear"]'), 'В «Бэклоге» у каждого проекта есть шестерёнка');
  const modal = page.locator('.ant-modal', { hasText: 'Параметры планирования' });
  const duration = modal.getByLabel('Разработка, дней');
  await expect(duration).toBeVisible();
  await d.caption('Здесь — сколько рабочих дней займёт каждая фаза');
  await d.show(modal.getByRole('heading', { name: 'Анализ', exact: true }).locator('xpath=..'),
    modal.getByRole('heading', { name: 'Разработка', exact: true }).locator('xpath=..'));
  await d.pause(600);

  await setNumber(d, duration, 10, 'Длительность можно задать вручную');
  await duration.press('Tab');
  await d.caption('Если поле пустое, сервис посчитает дни сам');
  await d.pause(600);
  const toJira = modal.getByRole('button', { name: 'К Jira' }).last();
  await d.click(toJira, '«К Jira» вернёт значение из Jira');
  await expect(toJira).toBeHidden();

  await setNumber(d, modal.getByLabel('Разработка, параллельность'), 2, 'Параллельность — сколько человек ведут фазу сразу');
  await page.mouse.move(700, 120);

  const hours = modal.locator('table', { hasText: 'Запланировать' });
  await expect(hours).toBeVisible({ timeout: 15_000 });
  await hours.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  await d.pause(700);
  await d.caption('Ниже — часы проекта: план, факт и сколько осталось запланировать');
  await d.show(hours);
  await d.pause(900);

  const edit = modal.getByRole('button', { name: 'Редактировать исходные часы' });
  await d.click(edit, 'Если часы из Jira устарели, поправьте их здесь');
  const drawer = page.locator('.ant-drawer-open', { hasText: 'Редактирование плана' });
  await expect(drawer).toBeVisible();
  const input = drawer.locator('tr', { hasText: 'Разработка' }).locator('input');
  const current = Number((await input.inputValue()) || '0');
  await setNumber(d, input, current + 10, 'Впишите новое значение');
  await d.type(drawer.locator('textarea'), 'Уточнили объём с заказчиком', 'И объясните, зачем правка нужна');
  await d.click(drawer.getByRole('button', { name: 'Сохранить' }), 'Сохраните');
  await expect(drawer).toBeHidden();

  await d.click(edit, 'Откройте правку ещё раз');
  await expect(drawer).toBeVisible();
  await d.click(drawer.getByRole('button', { name: /историю/ }), 'В истории видно, когда и почему меняли часы');
  const history = drawer.locator('table').last();
  await expect(history.locator('tbody tr', { hasText: 'Уточнили объём' }).first()).toBeVisible();
  await d.show(history);
  await d.waitVoice();
  await d.click(drawer.getByRole('button', { name: 'Сбросить к Jira' }), '«Сбросить к Jira» вернёт часы из Jira');
  await expect(drawer).toBeHidden();

  await d.click(modal.locator('.ant-modal-footer .ant-btn-primary'), 'Сохраните параметры');
  await expect(modal).toBeHidden();
  await page.mouse.move(700, 120);
  await d.caption('Ресурсный план учтёт их при следующем распределении');
  await d.show(row);
  await d.pause(800);
  await d.waitVoice();

  await d.caption('Готово', 2200);
  await d.save('backlog-planning-params');
});
