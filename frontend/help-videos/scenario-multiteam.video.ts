// Ролик «Как увидеть, какие команды уже взяли общий проект»: черновик сценария
// «Команды Альфа» → жёлтая полоса «N задач уже брали в план соседи» → плашка «в плане
// у K из N» у строки общей задачи → подсказка со статусами команд → «Показать
// только их» → проект включается галочкой, полоса исчезает.
// Данные подсаживаем в одноразовую копию базы (как scenario-review): общую
// задачу (RFA) делаем общей для трёх команд, эпик соседней команды «Дельта» с
// утверждённым сценарием переносим под неё, а эпик команды «Эта» помечаем
// выполненным. В afterAll всё возвращается.
import { expect, test } from '@playwright/test';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { Director } from './director.ts';
import { Prep, toTop } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
// Общий проект (RFA) — не включён в сценарий квартала Альфы.
const RFA_KEY = 'PRH-32212';
// Ещё один общий проект, который взяли соседи: на время ролика убираем его из подбора,
// чтобы полоса исчезла, когда включат первый.
const OTHER_RFA_KEY = 'PRH-29929';
// Эпик «Дельты» (включён в её утверждённый сценарий Q4) — переезжает под RFA.
const NEIGHBOR_EPIC_KEY = 'PRE-122804';
// Эпик «Эты» под той же RFA — становится выполненным.
const DONE_EPIC_KEY = 'PRE-122739';

function runDbPath(): string {
  const port = process.env.VIDEOS_BACKEND_PORT ?? '8012';
  return fileURLToPath(new URL(`../../data/demo_run_${port}.db`, import.meta.url));
}

interface IssueRow {
  id: string;
  parent_id: string | null;
  participating_teams: string | null;
  status: string;
  status_category: string | null;
}

let scenarioId = '';
let ownAllocId = '';
const saved: Partial<Record<'rfa' | 'neighbor' | 'done', IssueRow>> = {};

function issueByKey(db: DatabaseSync, key: string): IssueRow {
  const row = db
    .prepare('SELECT id, parent_id, participating_teams, status, status_category FROM issues WHERE key = ?')
    .get(key) as IssueRow | undefined;
  expect(row, `в демо-базе нет задачи ${key}`).toBeTruthy();
  return row!;
}

// Данные готовим до открытия окна — запись идёт с момента создания страницы.
test.beforeAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  await prep.header(TEAM, 2026, 4);
  // Полоса «брали в план соседи» бывает только в черновике; в конце вернём утверждённым.
  const scenario = await prep.scenario(TEAM, 2026, 4);
  scenarioId = scenario.id;
  await prep.draft(scenario);
  await prep.call('PATCH', `/backlog/projects/${OTHER_RFA_KEY}/included`, { team: TEAM, included: false });
  const own = await prep.row(scenarioId, RFA_KEY);
  ownAllocId = own.id;
  if (own.included) await prep.include(scenarioId, ownAllocId, false);

  const db = new DatabaseSync(runDbPath());
  db.exec('PRAGMA busy_timeout=5000');
  try {
    const rfa = issueByKey(db, RFA_KEY);
    const neighbor = issueByKey(db, NEIGHBOR_EPIC_KEY);
    const done = issueByKey(db, DONE_EPIC_KEY);
    saved.rfa = rfa;
    saved.neighbor = neighbor;
    saved.done = done;

    db.prepare('UPDATE issues SET participating_teams = ? WHERE id = ?').run(
      JSON.stringify([TEAM, 'Команда Дельта', 'Команда Эта']),
      rfa.id,
    );
    db.prepare('UPDATE issues SET parent_id = ? WHERE id = ?').run(rfa.id, neighbor.id);
    db.prepare("UPDATE issues SET status = 'ГОТОВО', status_category = 'done' WHERE id = ?").run(done.id);
  } finally {
    db.close();
  }

  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  if (ownAllocId) await prep.include(scenarioId, ownAllocId, false);

  if (saved.rfa) {
    const db = new DatabaseSync(runDbPath());
    db.exec('PRAGMA busy_timeout=5000');
    try {
      db.prepare('UPDATE issues SET participating_teams = ? WHERE id = ?').run(
        saved.rfa.participating_teams,
        saved.rfa.id,
      );
      db.prepare('UPDATE issues SET parent_id = ? WHERE id = ?').run(saved.neighbor!.parent_id, saved.neighbor!.id);
      db.prepare('UPDATE issues SET status = ?, status_category = ? WHERE id = ?').run(
        saved.done!.status,
        saved.done!.status_category,
        saved.done!.id,
      );
    } finally {
      db.close();
    }
  }
  await prep.call('PATCH', `/backlog/projects/${OTHER_RFA_KEY}/included`, { team: TEAM, included: true });
  if (scenarioId) await prep.approve(scenarioId);
  await prep.header(TEAM, 2026, 3);
  await prep.close();
});

test('scenario-multiteam', async ({ page }) => {
  const d = new Director(page);
  await d.install();
  await d.open(`/planning?scenario=${scenarioId}`, 'Как увидеть, какие команды уже взяли общий проект');

  const banner = page.locator('.ant-alert', { hasText: 'уже брали в план соседи' });
  await expect(banner).toBeVisible({ timeout: 20_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(1200);

  await toTop(d, banner);
  await d.caption('Сценарий в черновике — над списком появилась жёлтая полоса');
  await d.show(banner);
  await d.pause(800);
  await d.caption('Этот общий проект соседи уже взяли, а у нас он не включён');
  await d.pause(600);

  const row = page.locator(`[data-flip-wrapper][data-alloc-id="${ownAllocId}"]`);
  await d.waitVoice();
  await d.click(banner.getByRole('switch'), 'Включите «Показать только их» — останутся только такие проекты');
  await expect(banner.getByRole('switch')).toBeChecked();
  await page.mouse.move(700, 120);
  await d.pause(800);
  await expect(row).toBeVisible();
  await d.waitVoice();

  const tag = row.locator('.ant-tag', { hasText: /в плане у \d+ из \d+/ });
  await expect(tag).toBeVisible();
  await d.caption('У общего проекта — плашка: сколько команд уже взяли свою часть');
  await d.show(tag);
  await d.pause(600);

  await tag.hover();
  const tooltip = page.locator('.ant-tooltip:visible', { hasText: 'В плане у' });
  await expect(tooltip).toBeVisible({ timeout: 5_000 });
  await d.caption('В подсказке — каждая команда и что у неё с этим проектом');
  await d.show(tooltip);
  await d.pause(600);
  await d.caption('«В плане» — проект команды есть в утверждённом сценарии');
  await d.show(tooltip.getByText(/— в плане/));
  await d.pause(600);
  await d.caption('«Выполнен» — эпик команды уже закрыт в Jira');
  await d.show(tooltip.getByText(/выполнен/));
  await d.pause(600);
  await d.caption('«Эпик есть, в план не брали» — команда пока не включила его в план');
  await d.show(tooltip.getByText(/эпик есть, в план не брали/));
  await d.waitVoice();
  await page.mouse.move(700, 120);

  await d.click(row.getByRole('checkbox'), 'Нужный проект включите в сценарий галочкой');
  await expect(row.getByRole('checkbox')).toBeChecked({ timeout: 10_000 });
  await expect(banner).toBeHidden({ timeout: 10_000 });
  await page.mouse.move(700, 120);

  await d.caption('Проект включён — полоса пропала');
  await d.show(row);
  await d.waitVoice();

  await d.click(page.locator('.side-item', { hasText: 'Целевые задачи' }), 'Та же плашка есть и в «Целевых задачах»');
  await d.click(page.locator('[data-tour="backlog-tabs"] .ant-tabs-tab', { hasText: 'Бэклог' }));
  const backlogTag = page.locator('.ant-table-row .ant-tag', { hasText: /в плане у \d+ из \d+/ }).first();
  await expect(backlogTag).toBeVisible({ timeout: 20_000 });
  await d.pause(600);
  await d.caption('Там она стоит под названием, рядом с ключом');
  await d.show(backlogTag);
  await d.pause(800);

  await d.caption('Готово', 2200);
  await d.save('scenario-multiteam');
});
