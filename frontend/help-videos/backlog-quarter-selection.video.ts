// Ролик «Как отобрать задачи к кварталу»: вкладки «Утверждённые» / «Бэклог» / «Архив»,
// метки «Только спорные» и «В плане», приоритет → выключили «В план» — кандидат
// пропал из черновика сценария → архивирование, группировка архива по кварталам
// и возврат из архива.
import { expect, test, type APIRequestContext } from '@playwright/test';
import { Director } from './director.ts';

const TEAM = 'Команда Альфа';
const SCENARIO_NAME = 'Проверка отбора кандидатов';
const IDEA_TITLE = 'Настройка отчёта по остаткам';

interface ScenarioListItem { id: string; team: string | null; year: number | null; quarter: string | null }

/** Первый квартал, для которого у команды ещё нет сценария (не раньше текущего) —
 *  ролик детерминирован в любой день и не портит существующие сценарии команды. */
async function nextFreeQuarter(request: APIRequestContext, api: string): Promise<{ year: number; quarter: number }> {
  const res = await request.get(`${api}/planning/scenarios`, { params: { teams: TEAM } });
  expect(res.ok()).toBeTruthy();
  const list: ScenarioListItem[] = await res.json();
  const keys = list
    .filter((s) => s.team === TEAM && s.year != null && s.quarter != null)
    .map((s) => (s.year as number) * 4 + (Number((s.quarter as string).replace('Q', '')) - 1));
  const now = new Date();
  const currentKey = now.getFullYear() * 4 + Math.floor(now.getMonth() / 3);
  const nextKey = Math.max(currentKey, ...keys) + 1;
  return { year: Math.floor(nextKey / 4), quarter: (nextKey % 4) + 1 };
}

interface Ctx {
  scenarioId: string;
  itemId: string;
  itemTitle: string;
}

let ctx: Ctx | null = null;

test.beforeAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  expect((await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } })).ok()).toBeTruthy();

  // Свежая ручная идея, а не случайная задача из бэклога: у существующих задач
  // почти наверняка есть раскладка (пусть и не отмеченная галочкой) в одном из
  // утверждённых сценариев команды — архивировать такую сервис не даст.
  const createdIdea = await request.post(`${api}/backlog`, {
    data: {
      title: IDEA_TITLE, team: TEAM,
      estimate_analyst_hours: 8, estimate_dev_hours: 16, estimate_qa_hours: 4,
    },
  });
  expect(createdIdea.ok()).toBeTruthy();
  const idea: { id: string; title: string } = await createdIdea.json();

  const { year, quarter } = await nextFreeQuarter(request, api);
  const created = await request.post(`${api}/planning/scenarios`, {
    data: { name: SCENARIO_NAME, year, quarter, team: TEAM },
  });
  expect(created.ok()).toBeTruthy();
  const scenario: { id: string } = await created.json();

  ctx = {
    scenarioId: scenario.id,
    itemId: idea.id,
    itemTitle: idea.title,
  };
  await request.dispose();
});

test.afterAll(async ({ playwright }, testInfo) => {
  if (!ctx) return;
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  await request.delete(`${api}/planning/scenarios/${ctx.scenarioId}`);
  await request.delete(`${api}/backlog/${ctx.itemId}`);
  await request.dispose();
});

test('backlog-quarter-selection', async ({ page }) => {
  if (!ctx) throw new Error('Данные не подготовлены (beforeAll)');
  const c = ctx;
  const d = new Director(page);
  await d.install();

  // Съёмочный стенд не ходит в Jira: ответ на обновление подменяем.
  await page.route('**/api/v1/backlog/refresh-from-jira/stream', (route) => route.fulfill({
    contentType: 'text/event-stream',
    body: `data: ${JSON.stringify({ type: 'done', created: 0, updated: 12, archived: 0, restored: 0, jira_refreshed: 12 })}\n\n`,
  }));

  await d.open('/backlog', 'Как отобрать задачи к кварталу');
  const pane = page.locator('[data-tour="backlog-tabs"] .ant-tabs-tabpane-active');
  await expect(pane.locator('tbody tr.ant-table-row').first()).toBeVisible();
  await d.pause(800);
  await d.poster();
  await d.pause(1500);

  await d.click(
    page.getByRole('button', { name: /Обновить с Jira/ }),
    'Свежие данные подтягивает кнопка «Обновить с Jira»',
  );
  const refreshNotice = page.locator('.ant-notification-notice', { hasText: 'Данные обновлены из Jira' });
  await expect(refreshNotice).toBeVisible({ timeout: 30_000 });
  await d.waitVoice();
  await page.mouse.move(700, 120);

  const tabs = page.locator('[data-tour="backlog-tabs"] .ant-tabs-nav');
  await d.caption('Три вкладки: утверждённые проекты квартала, бэклог кандидатов и архив');
  await d.show(tabs);
  await d.pause(1400);

  await d.click(
    page.locator('[data-tour="backlog-tabs"] .ant-tabs-tab', { hasText: 'Бэклог' }),
    'На вкладке «Бэклог» — кандидаты в квартал',
  );

  const row = pane.locator(`tr[data-row-key="${c.itemId}"]`);
  await expect(row).toBeVisible({ timeout: 15_000 });
  await d.pause(1500); // шапка вкладки дорисовывается и сдвигает таблицу

  const disputedTag = page.locator('.ant-tag', { hasText: 'Только спорные' });
  if (await disputedTag.count()) {
    await d.click(disputedTag, 'Метка «Только спорные» оставляет проекты с расхождением оценок в Jira');
    await d.pause(1400);
    await d.click(disputedTag);
  }

  const search = page.getByPlaceholder('Ключ или название', { exact: true });
  await d.type(search, c.itemTitle, 'Нужную задачу проще найти по названию');
  await expect(row).toBeVisible();
  await d.waitVoice();

  const prioInput = row.getByLabel(`Приоритет ${c.itemTitle}`);
  await d.click(prioInput, 'Расставьте приоритет: 1 — самый высокий');
  await prioInput.press('Control+A');
  await prioInput.pressSequentially('2', { delay: 90 });
  await prioInput.press('Tab'); // Enter в этом поле значение сбрасывает
  await d.pause(1200);
  await expect(prioInput).toHaveValue('2');

  const inPlanSwitch = row.getByRole('switch');
  await d.click(inPlanSwitch, 'Заведомо непроходную идею выключите из плана');
  await expect(inPlanSwitch).not.toBeChecked();
  await page.mouse.move(1100, 160);

  await d.waitVoice();
  await search.fill('');

  const inPlanTag = page.getByRole('checkbox', { name: /В плане ·/ });
  await expect(inPlanTag).toBeVisible({ timeout: 15_000 });
  await d.click(inPlanTag, 'Отбор «В плане» скрывает выключенные идеи');
  await expect(row).toBeHidden();
  await d.pause(1400);
  await d.click(inPlanTag);
  await expect(row).toBeVisible();

  await d.click(page.locator('.side-item', { hasText: 'Сценарии' }), 'Перейдите в «Сценарии»');
  const select = page.locator('[data-tour="planning-scenario-select"]');
  await expect(select).toBeVisible();
  await d.click(select);
  await d.click(page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: SCENARIO_NAME }));

  const candidateRow = page.locator('[data-flip-wrapper]', { hasText: c.itemTitle });
  await expect(page.locator('[data-flip-wrapper]').first()).toBeVisible({ timeout: 15_000 });
  await expect(candidateRow).toHaveCount(0);
  await d.caption('Выключенной идеи в черновике сценария больше нет');
  await d.show(page.locator('.ant-card', { hasText: 'Элементы бэклога' }).first());
  await d.pause(2000);

  await d.click(page.locator('.side-item', { hasText: 'Целевые задачи' }), 'Вернитесь в «Целевые задачи»');
  await d.click(page.locator('[data-tour="backlog-tabs"] .ant-tabs-tab', { hasText: 'Бэклог' }));
  const row2 = pane.locator(`tr[data-row-key="${c.itemId}"]`);
  await expect(row2).toBeVisible({ timeout: 15_000 });
  await d.pause(1500);
  await search.fill(c.itemTitle);

  await d.click(row2.locator('[data-tour="backlog-archive"]'), 'Отложенную идею отправьте в архив');
  const archivePopconfirm = page.locator('.ant-popconfirm:visible');
  await expect(archivePopconfirm).toBeVisible();
  await page.mouse.move(700, 120); // иначе подсказка кнопки закрывает подтверждение
  await d.pause(500);
  await d.click(archivePopconfirm.getByRole('button', { name: 'OK' }), 'Подтвердите');
  await expect(row2).toHaveCount(0);
  await search.fill('');

  await d.click(
    page.locator('[data-tour="backlog-tabs"] .ant-tabs-tab', { hasText: 'Архив' }),
    'Идея переехала в «Архив»',
  );
  const archivedRow = pane.locator(`tr[data-row-key="${c.itemId}"]`);
  await expect(archivedRow).toBeVisible({ timeout: 15_000 });
  const groupBtn = page.getByRole('button', { name: /Группировать по кварталам|Сгруппировано по кварталам/ });
  await d.click(groupBtn, 'Большой архив удобно сгруппировать по кварталам');
  await d.pause(1400);
  await d.waitVoice();
  await d.click(groupBtn);
  await archivedRow.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await d.pause(600);

  await d.click(archivedRow.locator('[data-tour="backlog-restore"]'), 'И вернуть обратно в бэклог');
  const restorePopconfirm = page.locator('.ant-popconfirm:visible');
  await expect(restorePopconfirm).toBeVisible();
  await page.mouse.move(700, 120);
  await d.pause(500);
  await d.click(restorePopconfirm.getByRole('button', { name: 'OK' }), 'Подтвердите');
  await expect(archivedRow).toHaveCount(0);

  await d.click(
    page.locator('[data-tour="backlog-tabs"] .ant-tabs-tab', { hasText: 'Бэклог' }),
    'Снова на «Бэклог» — идея на месте',
  );
  const backRow = pane.locator(`tr[data-row-key="${c.itemId}"]`);
  await expect(backRow).toBeVisible({ timeout: 15_000 });
  await d.pause(1500);
  await d.show(backRow);
  await d.pause(1600);

  await d.caption('Готово', 2200);
  await d.save('backlog-quarter-selection');
});
