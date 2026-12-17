// Ролик «Как собрать сценарий квартала»: «Новый сценарий» на свободный квартал
// (название и команда подставились) → «Правила» → копия правил прошлого
// квартала → «Распределение»: проект без часов → «Оценка» → галочки, «На бэклог» тает,
// дефицит по роли появляется и уходит, «поднимать наверх».
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';
import { Prep, setNumber } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';

interface ScenarioListItem {
  year: number | null;
  quarter: string | null;
  team: string | null;
}

interface ApprovedScenario {
  id: string;
  name: string;
  team: string | null;
  year: number | null;
  quarter: string | null;
}

/** Проект, который оценивают в кадре. */
const ESTIMATED = 'PRH-33471';
/** Эти проекты команда оценила заранее; последний требует тестировщика, которого в команде нет. */
const READY = [
  { key: 'PRH-33067', hours: { analyst: 40, dev: 80, qa: 0 } },
  { key: 'PRH-33058', hours: { analyst: 24, dev: 60, qa: 0 } },
  { key: 'PRH-33056', hours: { analyst: 32, dev: 56, qa: 24 } },
];

let freeYear = 0;
let freeQuarter = 0;
let sourceScenario: ApprovedScenario | null = null;
// Заполняется внутри теста (сценарий создаётся на камеру) — id нужен только
// для очистки в afterAll.
let createdScenarioId: string | null = null;

test.beforeAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });

  expect((await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } })).ok()).toBeTruthy();

  // Первый квартал, для которого у команды ещё нет сценария (не раньше текущего) —
  // подготовка детерминирована в любой день и не зависит от состава демо-базы.
  const scenariosRes = await request.get(`${api}/planning/scenarios`, { params: { teams: TEAM } });
  expect(scenariosRes.ok()).toBeTruthy();
  const list: ScenarioListItem[] = await scenariosRes.json();
  const keys = list
    .filter((s) => s.team === TEAM && s.year != null && s.quarter != null)
    .map((s) => (s.year as number) * 4 + (Number((s.quarter as string).replace('Q', '')) - 1));
  const now = new Date();
  const currentKey = now.getFullYear() * 4 + Math.floor(now.getMonth() / 3);
  const nextKey = Math.max(currentKey, ...keys) + 1;
  freeYear = Math.floor(nextKey / 4);
  freeQuarter = (nextKey % 4) + 1;

  // Утверждённый сценарий команды прошлого квартала — источник для «Из сценария».
  const approvedRes = await request.get(`${api}/planning/scenarios`, { params: { status: 'approved', teams: TEAM } });
  expect(approvedRes.ok()).toBeTruthy();
  const approved: ApprovedScenario[] = await approvedRes.json();
  const withPeriod = approved.filter((s) => s.team === TEAM && s.year != null && s.quarter != null);
  expect(withPeriod.length, `нет утверждённых сценариев команды ${TEAM}`).toBeGreaterThan(0);
  sourceScenario = withPeriod.sort((a, b) => `${a.year} ${a.quarter}`.localeCompare(`${b.year} ${b.quarter}`)).at(-1)!;

  await request.dispose();

  // Оценки проектов на новый квартал — до создания сценария: черновик возьмёт их сам.
  const prep = await Prep.open(playwright, testInfo);
  for (const { key, hours } of READY) await prep.estimate(key, { team: TEAM, year: freeYear, quarter: freeQuarter }, hours);
  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  if (createdScenarioId) {
    await request.delete(`${api}/planning/scenarios/${createdScenarioId}`);
  }
  await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } });
  await request.dispose();
});

test('scenario-create', async ({ page }) => {
  const d = new Director(page);
  await d.install();

  await d.open('/planning', 'Как собрать сценарий квартала');
  await expect(page.locator('[data-tour="planning-capacity-panel"]')).toBeVisible({ timeout: 15_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(1500);

  // === Создание сценария на свободный квартал ===
  await d.click(page.locator('[data-tour="planning-new-scenario"]'), 'Нажмите «Новый сценарий»');

  const modal = page.locator('.ant-modal', { hasText: 'Новый сценарий квартала' });
  await expect(modal).toBeVisible();
  await d.pause(300);

  const periodItem = modal.locator('.ant-form-item', { hasText: 'Период' });
  const yearInput = periodItem.locator('input').first();
  const quarterSelect = periodItem.locator('.ant-select');

  await d.click(yearInput, 'Выберите год и свободный квартал');
  await yearInput.press('Control+A');
  await yearInput.pressSequentially(String(freeYear), { delay: 90 });
  await d.pause(400);

  await d.click(quarterSelect);
  await d.click(
    page.locator('.ant-select-dropdown:visible .ant-select-item-option', {
      hasText: new RegExp(`^Q${freeQuarter}$`),
    }),
  );

  const nameInput = modal.locator('#name');
  const teamField = modal.locator('.ant-form-item', { hasText: 'Команда' });
  await d.caption('Название и команда подставились сами');
  await d.show(nameInput, teamField);
  await d.pause(1200);

  await d.click(modal.locator('.ant-modal-footer .ant-btn-primary'), 'Нажмите «Создать»');
  await expect(modal).toBeHidden();

  await expect(page.getByText(`Q${freeQuarter} ${freeYear}`, { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(page.locator('.ant-badge-status-text', { hasText: 'Черновик' })).toBeVisible();

  const createdUrl = new URL(page.url());
  createdScenarioId = createdUrl.searchParams.get('scenario');
  expect(createdScenarioId, 'не удалось определить id созданного сценария').toBeTruthy();
  const api = String(test.info().config.metadata.backendUrl);

  // === Правила: скопировать из прошлого утверждённого сценария ===
  await d.click(page.locator('[data-tour="planning-tab-rules"]'), 'Откройте вкладку «Правила»');
  const rulesCard = page.locator('[data-tour="planning-rules-card"]');
  await expect(rulesCard).toBeVisible();

  await d.click(rulesCard.getByRole('button', { name: 'Из сценария' }), 'Скопируйте правила прошлого квартала');
  const popover = page.locator('.ant-popover:visible', { hasText: 'Скопировать правила из сценария' });
  await expect(popover).toBeVisible();
  await d.click(popover.locator('.ant-select'));
  // Список длинный и виртуальный: нужная строка может быть не отрисована — сужаем поиском.
  await page.keyboard.type(sourceScenario!.name, { delay: 60 });
  await d.click(
    page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: sourceScenario!.name }),
  );
  await d.click(popover.getByRole('button', { name: 'Скопировать' }));
  await expect(page.getByText(/Скопировано правил/)).toBeVisible({ timeout: 10_000 });

  await d.caption('Правила скопированы — часов на проекты стало меньше');
  await d.show(rulesCard);
  await d.pause(1400);

  // === Распределение ===
  await d.click(page.locator('[data-tour="planning-tab-distribution"]'), 'Откройте «Распределение»');

  const allocsRes = await page.request.get(`${api}/api/v1/planning/scenarios/${createdScenarioId}/allocations`);
  expect(allocsRes.ok()).toBeTruthy();
  const allocs = (await allocsRes.json()) as { id: string; jira_key: string | null }[];
  const rowOf = (key: string) => {
    const found = allocs.find((a) => a.jira_key === key);
    expect(found, `в новом сценарии нет проекта ${key}`).toBeTruthy();
    return page.locator(`[data-flip-wrapper][data-alloc-id="${found!.id}"] .backlog-row`);
  };

  const badge = page.locator('[data-testid="scenario-deficit-badge"]');
  const roleCard = page.locator('.ant-card', { hasText: 'Ресурс по ролям' });
  // «На бэклог» рисуется дважды (свёрнутый и развёрнутый варианты лежат в DOM
  // одновременно) — берём тот, что сейчас показан.
  const resourceRow = page.locator('div[aria-hidden="false"]', { hasText: 'На бэклог' }).first();

  // === Оценка проекта на квартал ===
  const first = rowOf(ESTIMATED);
  await expect(first).toBeVisible();
  await d.caption('Одна строка — один проект. Сначала оцените его на квартал');
  await d.show(first.getByText('Нет оценки на квартал'));
  await d.waitVoice();
  await d.click(first.getByRole('button', { name: `Оценка команды ${ESTIMATED}` }), 'Нажмите «Оценка» в строке проекта');
  const estimate = page.locator('.ant-modal', { hasText: 'Оценка проекта на квартал' });
  await expect(estimate).toBeVisible();
  await setNumber(d, estimate.getByLabel('Проект АН'), 50, 'Введите часы команды на этот квартал: сначала аналитика');
  await setNumber(d, estimate.getByLabel('Проект ПР'), 70, 'Затем разработчика');
  await d.waitVoice();
  await d.click(estimate.getByRole('button', { name: 'Сохранить оценку' }), 'Сохраните оценку');
  await expect(estimate).toBeHidden();
  await expect(first.getByText('120 ч')).toBeVisible({ timeout: 10_000 });
  await d.caption('Часы проекта появились в строке');
  await d.show(first.getByText('120 ч'));
  await d.waitVoice();

  // === Галочки ===
  // Кликаем прицельно по галочке: в центре строки — поля «Аналитик» и «Разработчик».
  const toggle = async (key: string, on: boolean, caption?: string) => {
    const row = rowOf(key);
    await d.click(row.locator('.ant-checkbox'), caption);
    await expect(row.locator('input[type="checkbox"]')).toBeChecked({ checked: on, timeout: 5_000 });
    await d.pause(300);
  };
  await toggle(ESTIMATED, true, 'Отметьте галочками проекты квартала');
  await toggle(READY[0].key, true);
  await toggle(READY[1].key, true);

  await d.caption('Остаток времени команды тает с каждым проектом');
  await d.show(resourceRow);
  await d.waitVoice();
  await d.caption('Справа сразу видно нагрузку команды по ролям');
  await d.show(roleCard);
  await d.waitVoice();

  await toggle(READY[2].key, true, 'Добавим проект, которому нужен тестировщик');
  await expect(badge).toBeVisible();
  await d.caption('Роли не хватает часов — появилась метка дефицита');
  await d.show(badge);
  await d.waitVoice();
  await toggle(READY[2].key, false, 'Снимите отметку — дефицит уходит');
  await expect(badge).toBeHidden();
  await d.waitVoice();

  await d.caption('Порядок подскажет приоритет проекта. Он задаётся в «Целевых задачах»');
  await d.show(first.locator('strong[title^="Приоритет"]'));
  await d.waitVoice();

  // === «поднимать наверх» ===
  await d.click(
    page.locator('[data-tour="planning-lift-toggle"] .ant-switch'),
    'Переключатель «поднимать наверх» ставит отмеченные проекты выше',
  );
  await d.pause(1200);

  await d.caption('Готово', 2200);
  await d.save('scenario-create');
});
