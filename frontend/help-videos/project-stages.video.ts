// Ролик «Как отметить этапы проекта: Discovery и Delivery»: «Целевые задачи» → «Этапы проекта» →
// эпику выбран Discovery и связан Delivery той же команды → пара видна в списке и в столбце
// «Тип этапа» → вкладки «Нет эпика» и «Без инициативы».
// Эпик без инициативы в демо-базе не встречается: в beforeAll ставим категорию «Проекты»
// одному отдельному эпику, в afterAll возвращаем прежнюю.
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';
import { Prep } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
const PROJECT = 'PRH-32212';
const DISCOVERY = 'PRH-32214';
const DELIVERY = 'PRE-123330';
const ORPHAN = 'PRE-125433';

interface Root { id: string; key: string; assigned_category: string | null }
let orphan: Root | undefined;

async function setCategory(prep: Prep, row: Root, code: string | null): Promise<void> {
  await prep.call('PUT', '/issues/batch-category', { issue_ids: [row.id], category_code: code, verify: !!code, overwrite: true });
}

test.beforeAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  await prep.header(TEAM, 2026, 4);
  const { items } = await prep.call<{ items: Root[] }>(
    'GET', `/issues/tree/roots?teams=${encodeURIComponent(TEAM)}&tab=stack&limit=500`,
  );
  orphan = items.find((i) => i.key === ORPHAN);
  expect(orphan, `нет эпика ${ORPHAN}`).toBeTruthy();
  await setCategory(prep, orphan!, 'initiatives_rfa');
  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  if (orphan) await setCategory(prep, orphan, orphan.assigned_category);
  await prep.header(TEAM, 2026, 3);
  await prep.close();
});

test('project-stages', async ({ page }) => {
  const d = new Director(page);
  await d.install();
  await d.open('/backlog?view=active', 'Как отметить этапы проекта: Discovery и Delivery');
  const pane = page.locator('[data-tour="backlog-tabs"] .ant-tabs-tabpane-active');
  await expect(pane.locator('tbody tr.ant-table-row').first()).toBeVisible({ timeout: 20_000 });
  await d.pause(900);
  await d.poster();
  await d.pause(800);

  await d.caption('Discovery — проработка: что делать и зачем. Delivery — сама реализация');
  await d.pause(800);
  await d.click(page.getByRole('button', { name: /Этапы проекта/ }), 'Откройте «Этапы проекта» в «Целевых задачах»');
  const drawer = page.locator('.ant-drawer-open', { hasText: 'Этапы проекта' });
  const rows = drawer.locator('tbody tr.ant-table-row');
  await expect(rows.first()).toBeVisible({ timeout: 15_000 });
  await d.caption('Здесь все эпики вашей команды внутри проектов');
  await d.show(drawer.locator('.ant-table'));
  await d.pause(500);

  await d.type(drawer.getByPlaceholder('Ключ или название эпика, инициативы'), PROJECT, 'Найдите проект по ключу');
  const row = drawer.locator(`tr[data-row-key="${DISCOVERY}"]`);
  await expect(row).toBeVisible();
  await d.click(row.getByRole('button', { name: 'Указать этап' }), 'У эпика нажмите «Указать этап»');

  const modal = page.locator('.ant-modal', { hasText: `Этап проекта · ${DISCOVERY}` });
  await expect(modal).toBeVisible();
  await d.click(modal.locator('.ant-radio-button-wrapper', { hasText: 'Discovery' }), 'Этот эпик — проработка. Выберите Discovery');
  await d.click(modal.getByText('Связать с эпиком Delivery'), 'Реализацию ведёт другой эпик — свяжите их');
  await d.click(modal.locator('.ant-select').last());
  await d.click(page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: DELIVERY }), 'Выберите эпик реализации');
  await page.mouse.move(700, 120);
  await d.caption('Если реализации ещё нет, отметьте «Ожидаем Delivery»');
  await d.show(modal.getByText('Ожидаем Delivery'));
  await d.waitVoice();
  await d.click(modal.getByRole('button', { name: 'Сохранить' }), 'Сохраните');
  await expect(modal).toBeHidden({ timeout: 10_000 });
  await page.mouse.move(700, 120);
  await expect(row.getByText('Discovery')).toBeVisible({ timeout: 10_000 });
  await d.caption('Пара связана: сразу видно, какой эпик за каким стоит');
  await d.show(row, drawer.locator(`tr[data-row-key="${DELIVERY}"]`));
  await d.pause(700);
  await d.waitVoice();

  await drawer.getByPlaceholder('Ключ или название эпика, инициативы').fill('');
  const tab = (text: string) => drawer.locator('.ant-radio-button-wrapper', { hasText: text });
  await d.click(tab('Нет эпика'), '«Нет эпика» — проекты, где у команды ещё нет своего эпика');
  await d.show(drawer.locator('.ant-table'));
  await d.pause(700);
  await d.waitVoice();
  await d.click(tab('Без инициативы'), '«Без инициативы» — эпики, которые не привязаны к проекту');
  await expect(rows.filter({ hasText: ORPHAN })).toBeVisible();
  await d.show(rows.filter({ hasText: ORPHAN }));
  await d.pause(500);
  await d.caption('В план они не попадут. Укажите инициативу в Jira или смените категорию');
  await d.show(drawer.locator('.ant-alert'));
  await d.waitVoice();
  await d.click(drawer.locator('.ant-drawer-close'), 'Закройте окно');
  await expect(drawer).toBeHidden();

  const stage = pane.locator('tbody tr.ant-table-row', { hasText: DISCOVERY }).locator('.backlog-kind').first();
  await page.getByPlaceholder('Ключ или название', { exact: true }).fill(PROJECT);
  const project = pane.locator('tbody tr.ant-table-row', { hasText: PROJECT }).first();
  await expect(project).toBeVisible({ timeout: 15_000 });
  if (!(await stage.isVisible())) await d.click(project.locator('button').first());
  await expect(stage).toBeVisible({ timeout: 10_000 });
  await d.caption('Типы видны и в таблице, в столбце «Тип этапа»');
  await d.show(stage);
  await d.pause(900);
  await d.waitVoice();

  await d.caption('Готово', 2200);
  await d.save('project-stages');
});
