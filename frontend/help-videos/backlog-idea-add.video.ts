// Ролик «Как завести идею и связать её с Jira»: Целевые задачи → «Идея вручную» →
// название, команда, оценки по ролям → в строке — заказчик, аналитик, разработчик,
// приоритет → карандаш (правка часов) → корзина → «Связать с Jira» с загруженной инициативой →
// идея стала проектом из Jira.
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';

const TEAM = 'Команда Альфа';
const TITLE = 'Отчёт по остаткам на складе';

type BacklogRow = { id: string; title: string; issue_id: string | null };

/** Инициатива команды, загруженная из Jira, но ещё не попавшая в бэклог. */
const JIRA_KEY = 'PRH-33375';
let createdId: string | null = null;

test.beforeAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  expect((await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } })).ok()).toBeTruthy();
  await request.dispose();
});

test.afterAll(async ({ playwright }, testInfo) => {
  if (!createdId) return;
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  await request.delete(`${api}/backlog/${createdId}`);
  await request.dispose();
});

test('backlog-idea-add', async ({ page }) => {
  const d = new Director(page);
  await d.install();

  // Боковая ссылка «Целевые задачи» ведёт на голый /backlog (без ?view=) — открываем
  // так и переключаемся на «Бэклог» кликом по вкладке, а не query-параметром в URL,
  // иначе редундантный клик по разделу в кадре сбросил бы вкладку обратно.
  await d.open('/backlog', 'Как завести идею и связать её с Jira');
  const pane = page.locator('[data-tour="backlog-tabs"] .ant-tabs-tabpane-active');
  await expect(pane.locator('tbody tr.ant-table-row').first()).toBeVisible();
  await d.pause(800);
  await d.poster();
  await d.pause(1500);

  await d.click(page.locator('.side-item', { hasText: 'Целевые задачи' }), 'Откройте раздел «Целевые задачи»');
  await d.click(
    page.locator('[data-tour="backlog-tabs"] .ant-tabs-tab', { hasText: 'Бэклог' }),
    'Перейдите на вкладку «Бэклог»',
  );
  await expect(pane.locator('tbody tr.ant-table-row').first()).toBeVisible();
  await d.pause(1500); // шапка вкладки дорисовывается и сдвигает кнопки

  await d.click(page.locator('[data-tour="backlog-manual-idea"]'), 'Нажмите «Идея вручную»');
  const modal = page.locator('.ant-modal', { hasText: 'Новая идея' });
  await expect(modal).toBeVisible();

  const field = (label: string) => modal.locator('.ant-form-item', { hasText: label }).last();
  await d.type(field('Название').locator('input'), TITLE, 'Название — своими словами, задачи в Jira ещё нет');
  await d.click(field('Команда').locator('.ant-select'), 'Выберите команду');
  await d.click(page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: new RegExp(`^${TEAM}$`) }));
  await d.type(field('АН ч').locator('input'), '24', 'Оцените часы по ролям');
  await d.type(field('ПР ч').locator('input'), '80');
  await d.type(field('ТС ч').locator('input'), '16');

  await d.click(modal.locator('.ant-modal-footer .ant-btn-primary'), 'Сохраните идею');
  await expect(modal).toBeHidden();

  const newRow = pane.locator('tbody tr', { hasText: TITLE });
  await expect(newRow).toBeVisible({ timeout: 20_000 });

  // Дальше идею находим и правим по её собственному id — так надёжнее, чем по тексту:
  // после привязки к Jira название в строке сменится.
  const api = `${String(test.info().config.metadata.backendUrl)}/api/v1`;
  const created: BacklogRow[] = await (
    await page.request.get(`${api}/backlog`, { params: { view: 'active', teams: TEAM } })
  ).json();
  const item = created.find((it) => it.title === TITLE);
  if (!item) throw new Error('Идея не найдена после создания');
  createdId = item.id;

  const row = pane.locator(`tr[data-row-key="${createdId}"]`);

  const search = page.getByPlaceholder('Ключ или название', { exact: true });
  await d.type(search, 'на складе', 'Идея появилась в бэклоге — найдите её по названию');
  await expect(row).toBeVisible();
  await d.waitVoice();

  const option = (text: string | RegExp) => page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: text }).first();
  const field2 = (label: string) => row.locator('.ant-select', { has: page.getByLabel(`${label} ${TITLE}`) });

  const prio = row.getByLabel(`Приоритет ${TITLE}`);
  await d.type(prio, '3', 'В строке идеи задайте приоритет: 1 — самый высокий');
  await prio.press('Tab'); // Enter в этом поле значение сбрасывает
  await d.pause(1200);
  await expect(prio).toHaveValue('3');

  await d.click(field2('Аналитик'), 'Укажите аналитика, разработчика и заказчика');
  await page.keyboard.type('Акимова', { delay: 90 });
  await d.click(option('Акимова Алина'));
  await d.click(field2('Разработчик'));
  await page.keyboard.type('Носков', { delay: 90 });
  await d.click(option('Носков Денис'));
  await d.click(field2('Заказчик'));
  await page.keyboard.type('Заказчик 87', { delay: 80 });
  await d.click(option(/^Заказчик 87$/), 'Заказчика выберите из списка или впишите нового');

  await page.mouse.move(1100, 160);
  await d.click(row.locator('button:has(.anticon-edit)'), 'Карандаш открывает идею на правку — поправьте часы');
  const editModal = page.locator('.ant-modal', { hasText: 'Редактирование идеи' });
  await expect(editModal).toBeVisible();
  const devHours = editModal.locator('.ant-form-item', { hasText: 'ПР ч' }).last().locator('input');
  await d.click(devHours);
  await devHours.press('Control+A');
  await devHours.pressSequentially('96', { delay: 90 });
  await d.click(editModal.locator('.ant-modal-footer .ant-btn-primary'));
  await expect(editModal).toBeHidden();
  await page.mouse.move(1100, 160);
  await d.caption('Если идея не нужна, удалите её корзиной');
  await d.show(row.locator('button:has(.anticon-delete)'));
  await d.pause(600);

  await d.click(row.locator('[data-tour="backlog-link-jira"]'), 'Когда инициатива появится в Jira — свяжите её с идеей');
  const linkModal = page.locator('.ant-modal', { hasText: 'Связать идею с Jira-задачей' });
  await expect(linkModal).toBeVisible();
  await d.caption('Название и часы возьмутся из Jira');
  await d.show(linkModal.locator('.ant-alert'));
  await d.type(linkModal.locator('#jira_key'), JIRA_KEY, 'Укажите ключ инициативы');
  await d.click(linkModal.locator('.ant-modal-footer .ant-btn-primary'), 'Свяжите');
  await expect(linkModal).toBeHidden({ timeout: 15_000 });

  await search.fill(JIRA_KEY);
  const linkedRow = pane.locator('tbody tr', { hasText: JIRA_KEY }).first();
  await expect(linkedRow).toBeVisible({ timeout: 20_000 });
  await page.mouse.move(1100, 160);
  await linkedRow.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await d.caption('Идея стала проектом из Jira. Его можно брать в «Сценарии»');
  await d.show(linkedRow);
  await d.pause(900);

  await d.caption('Готово', 2200);
  await d.save('backlog-idea-add');
});
