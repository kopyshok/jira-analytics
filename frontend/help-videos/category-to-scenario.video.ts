// Ролик «Как инициатива попадает в сценарий»: Категории задач → инициативе выбрать
// категорию «Проекты» и сохранить → очередь «Проекты» → «Целевые задачи», вкладка
// «Бэклог»: строка появилась сама → «Сценарии»: проект среди строк черновика.
// Черновик сценария команды на свободный квартал создаётся в beforeAll (API) и
// удаляется в afterAll — он существует только на время этого ролика.
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';
import { toTop } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
const CATEGORY = 'Проекты';
const CATEGORY_CODE = 'initiatives_rfa';
/** Инициатива команды: на время ролика снимаем с неё категорию — она ждёт разбора. */
const ISSUE_KEY = 'PRH-30502';

interface ScenarioListItem {
  year: number | null;
  quarter: string | null;
  team: string | null;
}
interface IssueRoot {
  id: string;
  key: string;
  summary: string;
  category: string | null;
  assigned_category: string | null;
  category_verified: boolean;
  is_context: boolean;
  has_children: boolean;
  descendant_match_count: number;
}
interface Alloc {
  id: string;
  jira_key: string | null;
}

let scenarioId = '';
let scenarioName = '';
let candidate: IssueRoot | undefined;

test.beforeAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  const getJson = async <T,>(url: string): Promise<T> => {
    const res = await request.get(url);
    expect(res.ok(), url).toBeTruthy();
    return (await res.json()) as T;
  };

  expect((await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } })).ok()).toBeTruthy();

  // Первый свободный квартал команды — сценарий детерминирован в любой день.
  const scenarios = await getJson<ScenarioListItem[]>(`${api}/planning/scenarios?teams=${encodeURIComponent(TEAM)}`);
  const keys = scenarios
    .filter((s) => s.team === TEAM && s.year != null && s.quarter != null)
    .map((s) => (s.year as number) * 4 + (Number((s.quarter as string).replace('Q', '')) - 1));
  const now = new Date();
  const currentKey = now.getFullYear() * 4 + Math.floor(now.getMonth() / 3);
  const nextKey = Math.max(currentKey, ...keys) + 1;
  const year = Math.floor(nextKey / 4);
  const quarter = (nextKey % 4) + 1;
  scenarioName = `${year} Q${quarter} ${TEAM}`;

  const created = await request.post(`${api}/planning/scenarios`, {
    data: { name: scenarioName, year, quarter, team: TEAM },
  });
  expect(created.ok(), await created.text()).toBeTruthy();
  scenarioId = (await created.json()).id as string;

  const { items } = await getJson<{ items: IssueRoot[] }>(
    `${api}/issues/tree/roots?teams=${encodeURIComponent(TEAM)}&tab=initiatives&limit=500`,
  );
  candidate = items.find((i) => i.key === ISSUE_KEY);
  expect(candidate, `нет инициативы ${ISSUE_KEY}`).toBeTruthy();
  expect((await request.put(`${api}/issues/batch-category`, {
    data: { issue_ids: [candidate!.id], category_code: null, verify: false, overwrite: true },
  })).ok()).toBeTruthy();

  await request.dispose();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  if (scenarioId) await request.delete(`${api}/planning/scenarios/${scenarioId}`);
  // Категория снова на месте, даже если съёмка оборвалась.
  if (candidate) {
    await request.put(`${api}/issues/batch-category`, {
      data: { issue_ids: [candidate.id], category_code: CATEGORY_CODE, verify: true, overwrite: true },
    });
  }
  await request.dispose();
});

test('category-to-scenario', async ({ page }) => {
  const d = new Director(page);
  await d.install();

  const api = `${String(test.info().config.metadata.backendUrl)}/api/v1`;
  const issue = candidate!;

  await d.open('/categories', 'Как инициатива попадает в сценарий');
  const table = page.locator('[data-tour="categories-table"]');
  const row = table.locator(`tr[data-row-key="${issue.id}"]`);
  await expect(row).toBeVisible({ timeout: 20_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(1500);

  await d.caption('В «К разбору» лежит новая инициатива. Её нужно спланировать');
  await d.show(row);
  await d.waitVoice();

  const picker = row.locator('td.category-column .ant-select');
  await d.click(picker, 'Откройте список категорий');
  const menu = page.locator('.category-quick-menu:visible');
  await expect(menu).toBeVisible();
  await page.keyboard.type('проект', { delay: 110 });
  await d.waitVoice();
  await d.click(menu.locator('.ant-select-item-option', { hasText: new RegExp(`^${CATEGORY}$`) }), 'Выберите «Проекты»');
  await d.click(row.getByTitle('Сохранить категорию'), 'Сохраните — кнопка с галочкой');
  await expect(row).toHaveCount(0, { timeout: 15_000 });
  await page.mouse.move(700, 120);

  const projects = page.locator('[data-tour="categories-queues"] .category-queue-card')
    .filter({ has: page.getByText('Проекты', { exact: true }) });
  await d.click(projects, 'Инициатива перешла в очередь «Проекты»');
  const queued = table.locator(`tr[data-row-key="${issue.id}"]`);
  await expect(queued).toBeVisible({ timeout: 15_000 });
  await queued.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await d.show(queued);
  await d.waitVoice();

  await d.click(page.locator('.side-item', { hasText: 'Целевые задачи' }), 'Теперь она сама появится в «Целевых задачах»');
  const tabs = page.locator('[data-tour="backlog-tabs"]');
  await expect(tabs).toBeVisible({ timeout: 15_000 });
  await d.waitVoice();
  await d.click(tabs.locator('.ant-tabs-tab', { hasText: 'Бэклог' }), 'Откройте «Бэклог» — отсюда проекты попадают в план');
  await d.type(page.getByPlaceholder('Ключ или название'), issue.key, 'Найдите проект по ключу');
  const backlogRow = tabs.locator('.ant-tabs-tabpane-active tbody tr', { hasText: issue.key }).first();
  await expect(backlogRow).toBeVisible({ timeout: 20_000 });
  await d.caption('Он уже здесь');
  await d.show(backlogRow);
  await d.waitVoice();
  await d.caption('Переключатель «В план» включён — проект попадёт в черновики сценариев');
  await d.show(backlogRow.getByRole('switch'));
  await d.waitVoice();

  await d.click(page.locator('.side-item', { hasText: 'Сценарии' }), 'Откройте «Сценарии»');
  await d.click(page.locator('[data-tour="planning-scenario-select"]'), 'Выберите черновик квартала');
  await d.click(page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: scenarioName }));
  const allocRes = await page.request.get(`${api}/planning/scenarios/${scenarioId}/allocations`);
  expect(allocRes.ok()).toBeTruthy();
  const alloc = ((await allocRes.json()) as Alloc[]).find((a) => a.jira_key === issue.key);
  expect(alloc, `Нет ${issue.key} в черновике сценария`).toBeTruthy();
  const candidateRow = page.locator(`[data-flip-wrapper][data-alloc-id="${alloc!.id}"] .backlog-row`);
  await expect(candidateRow).toBeVisible({ timeout: 20_000 });
  // Строка последняя в списке: добавляем место снизу, чтобы её не закрыла подпись.
  await candidateRow.evaluate((el) => { (el.closest('.ant-card') as HTMLElement).style.marginBottom = '420px'; });
  await toTop(d, candidateRow);
  await d.caption('Проект уже в списке. Оцените его и отметьте галочкой');
  await d.show(candidateRow);
  await d.waitVoice();

  const roleCard = page.locator('.ant-card', { hasText: 'Ресурс по ролям' });
  await d.caption('После этого его часы лягут в план команды');
  await d.show(roleCard);
  await d.pause(1600);

  await d.caption('Готово', 2200);
  await d.save('category-to-scenario');
});
