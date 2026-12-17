// Ролик «Как утвердить сценарий и что дальше»: черновик с отмеченными проектами
// (подготовлен в beforeAll) → «Утвердить» → окно «Утвердить результаты квартала?» →
// заставка → проекты появились в «Целевых задачах» на вкладке «Утверждённые» →
// «Диаграмма» открывает ресурсный план → «Распределить» → «В черновик».
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';
import { approveOnCamera, Prep } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';

interface ScenarioListItem {
  year: number | null;
  quarter: string | null;
  team: string | null;
}

/** Проекты квартала с оценкой команды; у первых двух есть свой эпик Delivery. */
const PROJECTS = [
  { key: 'PRH-33067', epic: 'PRE-121738', hours: { analyst: 40, dev: 80, qa: 0 } },
  { key: 'PRH-33058', epic: 'PRE-121760', hours: { analyst: 24, dev: 60, qa: 0 } },
  { key: 'PRH-33056', epic: null, hours: { analyst: 32, dev: 56, qa: 0 } },
];

let scenarioId = '';
let freeYear = 0;
let freeQuarter = 0;
const includedIds: string[] = [];

test.beforeAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  const getJson = async <T,>(url: string, params?: Record<string, string>): Promise<T> => {
    const res = await request.get(url, params ? { params } : undefined);
    expect(res.ok(), url).toBeTruthy();
    return (await res.json()) as T;
  };

  expect((await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } })).ok()).toBeTruthy();

  // Первый квартал, для которого у команды ещё нет сценария — детерминировано
  // в любой день, не зависит от состава демо-базы.
  const list = await getJson<ScenarioListItem[]>(`${api}/planning/scenarios`, { teams: TEAM });
  const keys = list
    .filter((s) => s.team === TEAM && s.year != null && s.quarter != null)
    .map((s) => (s.year as number) * 4 + (Number((s.quarter as string).replace('Q', '')) - 1));
  const now = new Date();
  const currentKey = now.getFullYear() * 4 + Math.floor(now.getMonth() / 3);
  const nextKey = Math.max(currentKey, ...keys) + 1;
  freeYear = Math.floor(nextKey / 4);
  freeQuarter = (nextKey % 4) + 1;

  const created = await request.post(`${api}/planning/scenarios`, {
    data: { name: `${freeYear} Q${freeQuarter} ${TEAM}`, year: freeYear, quarter: freeQuarter, team: TEAM },
  });
  expect(created.ok()).toBeTruthy();
  scenarioId = (await created.json()).id;

  await request.dispose();

  const prep = await Prep.open(playwright, testInfo);
  // Шапка — на квартале сценария: вкладка «Утверждённые» показывает квартал из шапки.
  await prep.header(TEAM, freeYear, freeQuarter);
  for (const { key, epic, hours } of PROJECTS) {
    await prep.estimate(key, { team: TEAM, year: freeYear, quarter: freeQuarter, scenario: scenarioId }, hours);
    const row = await prep.row(scenarioId, key);
    await prep.include(scenarioId, row.id, true);
    includedIds.push(row.id);
    if (epic) {
      await prep.stage(epic, TEAM, 'delivery');
      await prep.deliver(scenarioId, TEAM, key, epic);
    }
  }
  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  if (scenarioId) {
    // Утверждённый лишний сценарий команды ломает ролики ресурсного планирования —
    // возвращаем в черновик (если тест упал до этого шага) и удаляем целиком.
    const res = await request.get(`${api}/planning/scenarios/${scenarioId}`);
    if (res.ok()) {
      const s: { status: string } = await res.json();
      if (s.status === 'approved') {
        await request.post(`${api}/planning/scenarios/${scenarioId}/revert-to-draft`);
      }
    }
    await request.delete(`${api}/planning/scenarios/${scenarioId}`);
  }
  await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } });
  await request.put(`${api}/users/me/period`, { data: { year: 2026, quarter: 3 } });
  await request.dispose();
});

test('scenario-approve', async ({ page }) => {
  const d = new Director(page);
  await d.install();

  await d.open(`/planning?scenario=${scenarioId}`, 'Как утвердить сценарий и что дальше');
  await expect(page.locator('.ant-badge-status-text', { hasText: 'Черновик' })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText(new RegExp(`включено ${includedIds.length} из`))).toBeVisible();
  await d.pause(1000);
  await d.poster();
  await d.pause(1700);

  const firstIncludedRow = page.locator(`[data-flip-wrapper][data-alloc-id="${includedIds[0]}"] .backlog-row`);
  await d.caption('В сценарии уже отмечены и оценены проекты квартала');
  await d.show(firstIncludedRow);
  await d.pause(2000);

  const roleCard = page.locator('.ant-card', { hasText: 'Ресурс по ролям' });
  await d.caption('Время команды под них уже посчитано');
  await d.show(roleCard);
  await d.pause(1800);

  // === Утвердить ===
  await approveOnCamera(d, page);
  const statusBadge = page.locator('.ant-badge-status-text', { hasText: 'Утверждён' });

  await d.caption('Статус сменился, отметки и исполнители заблокированы');
  await d.show(statusBadge);
  await d.pause(1800);

  // === «Целевые задачи» → «Утверждённые» ===
  await d.click(page.locator('.side-item', { hasText: 'Целевые задачи' }), 'Откройте «Целевые задачи»');
  await expect(page).toHaveURL(/\/backlog/);
  const approvedTab = page.getByRole('tab', { name: /Утверждённые/ });
  await expect(approvedTab).toHaveAttribute('aria-selected', 'true', { timeout: 15_000 });
  await d.caption('Проекты квартала собраны на вкладке «Утверждённые»');
  await d.show(approvedTab);
  await d.waitVoice();
  const projectRow = (key: string) => page.getByText(key, { exact: true }).first();
  await expect(projectRow(PROJECTS[0].key)).toBeVisible({ timeout: 15_000 });
  await d.caption('Здесь все проекты, которые вы отметили в сценарии');
  await d.show(page.locator('tr', { has: projectRow(PROJECTS[0].key) }).first());
  await d.waitVoice();
  await d.caption('Квартал выбирается в шапке');
  await d.show(page.locator('[data-tour="header-period"]'));
  await d.waitVoice();

  // === Назад к сценарию → «Диаграмма» ===
  await d.waitVoice();
  await d.click(page.locator('.side-item', { hasText: 'Сценарии' }), 'Вернитесь в «Сценарии»');
  await expect(page.locator('[data-tour="planning-diagram"]')).toBeVisible({ timeout: 15_000 });
  await d.pause(900);

  await d.click(page.locator('[data-tour="planning-diagram"]'), 'Кнопка «Диаграмма» открывает ресурсный план');
  await expect(page).toHaveURL(/\/resource-planning/);
  await expect(page.locator('[data-tour="rp-gantt"]')).toBeVisible({ timeout: 20_000 });
  await d.pause(900);

  await d.caption('План создан, но фазы пока не расставлены');
  await d.show(page.locator('[data-tour="rp-distribute"]'));
  await d.pause(1400);

  await d.click(page.locator('[data-tour="rp-distribute"]'), 'Нажмите «Распределить»');
  await expect(page.getByText('Расписание рассчитано')).toBeVisible({ timeout: 30_000 });
  await d.caption('Расписание рассчитано — фазы расставлены по людям');
  await d.show(page.locator('[data-tour="rp-gantt"]'));
  await d.pause(2400);

  const firstDevPhase = page.locator('[data-gantt-row="true"]', { hasText: 'Разработка' }).first();
  await d.caption('У каждой фазы — свой исполнитель и даты');
  await d.show(firstDevPhase);
  await d.pause(2000);

  const loadPanel = page.locator('[data-tour="rp-load"]');
  await d.caption('Ниже видно, кто и насколько загружен по дням');
  await d.show(loadPanel);
  await d.pause(1800);

  // === Назад к сценарию → «В черновик» ===
  await d.waitVoice();
  await d.click(page.locator('.side-item', { hasText: 'Сценарии' }), 'Снова откройте «Сценарии»');
  await expect(page.locator('[data-tour="planning-revert"]')).toBeVisible({ timeout: 15_000 });
  await d.pause(900);

  await d.click(page.locator('[data-tour="planning-revert"]'), 'Если нужно поправить — «В черновик» вернёт сценарий');
  await expect(page.locator('.ant-badge-status-text', { hasText: 'Черновик' })).toBeVisible({ timeout: 15_000 });
  await d.pause(1800);

  await d.caption('Готово', 2200);
  await d.save('scenario-approve');
});
