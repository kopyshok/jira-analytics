// Ролик «Как пересмотреть сценарий в середине квартала»: у утверждённого
// сценария новый отпуск сотрудника (заведён через «Ресурсы») показывает полосу
// «Доступность изменилась» → «Пересмотреть сценарий» → «Оценка» проекта меняется
// с учётом прошлых кварталов → «Утвердить» снова (новая ревизия) → «История» (состав и доступность
// по ревизиям) → «Сравнить» с другим сценарием → «Экспорт». В конце сценарий
// остаётся утверждён, отпуск убран.
// Кнопку «Diff» сознательно не показываем: она сравнивает черновик с первым по
// алфавиту утверждённым сценарием КВАРТАЛА (а не команды) — у демо-базы это
// сценарий другой команды, и в кадре мелькнули бы чужие задачи. Так и задумано
// в сервисе (см. docs/help/planning.md, «Diff» показывает много изменений...),
// но для ролика это путаница, а не то, что мы объясняем.
import { expect, test } from '@playwright/test';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { Director } from './director.ts';
import { approveOnCamera, Prep, setNumber } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
/** Проект сценария Q4 2026: 160 часов, в прошлом квартале по нему уже списывали. */
const PROJECT = 'PRH-33428';

interface ScenarioItem {
  id: string;
  name: string;
  year: number | null;
  quarter: string | null;
  team: string | null;
  status: 'draft' | 'approved';
}

interface Employee {
  employee_id: string;
  display_name: string;
}

interface AbsenceReason {
  id: string;
  label: string;
  is_planned: boolean;
}

interface Absence {
  id: string;
  employee_id: string;
  start_date: string;
  end_date: string;
}

let scenarioId = '';
let allocId = '';
let absenceEmployeeName = '';
let absenceId = '';
let compareScenarioName: string | null = null;

// Данные готовим до открытия окна — запись идёт с момента создания страницы.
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

  const scenarios = await getJson<ScenarioItem[]>(
    `${api}/planning/scenarios?teams=${encodeURIComponent(TEAM)}`,
  );
  const scenario = scenarios.find((s) => s.team === TEAM && s.year === 2026 && s.quarter === 'Q4');
  expect(scenario, `нет сценария Q4 2026 команды ${TEAM}`).toBeTruthy();
  scenarioId = scenario!.id;
  // Демо-сценарий утверждён ещё по эпикам — переутверждаем по проектам, как делают теперь.
  const prep = await Prep.open(playwright, testInfo);
  await prep.header(TEAM, 2026, 4);
  await prep.draft(scenario!);
  // Прежние ревизии хранят эпики — без них «История» показывает состав по проектам.
  const db = new DatabaseSync(fileURLToPath(new URL(`../../data/demo_run_${process.env.VIDEOS_BACKEND_PORT ?? '8012'}.db`, import.meta.url)));
  db.exec('PRAGMA busy_timeout=5000');
  db.prepare('DELETE FROM scenario_revision_items WHERE revision_id IN (SELECT id FROM scenario_revisions WHERE scenario_id = ?)').run(scenarioId);
  db.close();
  await prep.approve(scenarioId);
  allocId = (await prep.row(scenarioId, PROJECT)).id;
  await prep.close();

  // Второй сценарий для кнопки «Сравнить» — предыдущий квартал той же команды,
  // а если его нет, любой другой утверждённый сценарий команды.
  const compareCandidate =
    scenarios.find(
      (s) => s.team === TEAM && s.id !== scenarioId && s.status === 'approved' && s.year === 2026 &&
        (s.quarter === 'Q3' || s.quarter === 'Q2'),
    ) ?? scenarios.find((s) => s.team === TEAM && s.id !== scenarioId && s.status === 'approved');
  compareScenarioName = compareCandidate?.name ?? null;

  // Отпуск сотруднику команды — появится полоса «Доступность изменилась».
  const resource = await getJson<{ employees: Employee[] }>(
    `${api}/planning/scenarios/${scenarioId}/resource`,
  );
  const reasons = await getJson<AbsenceReason[]>(`${api}/capacity/absence-reasons`);
  const reason = reasons.find((r) => r.label === 'Отпуск' && r.is_planned);
  expect(reason, 'в справочнике нет причины «Отпуск»').toBeTruthy();

  const candidateWindows: [string, string][] = [
    ['2026-11-09', '2026-11-13'],
    ['2026-11-23', '2026-11-27'],
    ['2026-12-07', '2026-12-11'],
    ['2026-10-19', '2026-10-23'],
  ];
  let picked: Employee | null = null;
  let pickedWindow: [string, string] | null = null;
  for (const emp of resource.employees) {
    const existing = await getJson<Absence[]>(`${api}/capacity/absences?employee_id=${emp.employee_id}`);
    const free = candidateWindows.find(([s, e]) => !existing.some((a) => a.start_date <= e && a.end_date >= s));
    if (free) {
      picked = emp;
      pickedWindow = free;
      break;
    }
  }
  expect(picked && pickedWindow, 'не нашлось свободного окна для отпуска').toBeTruthy();
  absenceEmployeeName = picked!.display_name;

  const created = await request.post(`${api}/capacity/absences`, {
    data: {
      employee_id: picked!.employee_id,
      start_date: pickedWindow![0],
      end_date: pickedWindow![1],
      reason_id: reason!.id,
    },
  });
  expect(created.ok()).toBeTruthy();
  const absence = (await created.json()) as Absence;
  absenceId = absence.id;

  await request.dispose();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: testInfo.project.use.storageState as string,
  });
  if (absenceId) await request.delete(`${api}/capacity/absences/${absenceId}`);
  if (scenarioId) {
    const res = await request.get(`${api}/planning/scenarios/${scenarioId}`);
    if (res.ok()) {
      const s = (await res.json()) as { status: string };
      if (s.status !== 'approved') await request.post(`${api}/planning/scenarios/${scenarioId}/approve`);
    }
  }
  await request.put(`${api}/users/me/period`, { data: { year: 2026, quarter: 3 } });
  await request.dispose();
});

test('scenario-review', async ({ page }) => {
  const d = new Director(page);
  await d.install();
  await d.open(`/planning?scenario=${scenarioId}`, 'Как пересмотреть сценарий в середине квартала');

  const driftText = page.locator('span', { hasText: /Доступность изменилась/ });
  await expect(driftText).toBeVisible({ timeout: 20_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(1200);

  await d.click(driftText, 'Появилась полоса «Доступность изменилась»');
  const addedLine = page.getByText(/Добавлено:/).first();
  await expect(addedLine).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText(absenceEmployeeName).first()).toBeVisible();
  await d.caption('Отпуск из «Ресурсов» изменил доступность команды');
  await d.show(addedLine);
  await d.pause(1800);

  await d.click(page.getByRole('button', { name: 'Пересмотреть сценарий' }), 'Нажмите «Пересмотреть сценарий»');
  await expect(page.locator('.ant-badge-status-text', { hasText: 'Черновик' })).toBeVisible({ timeout: 15_000 });
  await d.pause(600);

  const row = page.locator(`[data-flip-wrapper][data-alloc-id="${allocId}"]`);
  await expect(row).toBeVisible();
  await row.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  await d.pause(600);

  await d.click(row.getByRole('button', { name: `Оценка команды ${PROJECT}` }), 'Уточните часы проекта: нажмите «Оценка» в его строке');
  const estimate = page.locator('.ant-modal', { hasText: 'Оценка проекта на квартал' });
  await expect(estimate).toBeVisible();
  const history = estimate.getByRole('region', { name: 'Часы проекта по кварталам' });
  await expect(history).toBeVisible({ timeout: 10_000 });
  await d.caption('Ниже видно, сколько часов команда планировала и списала раньше');
  await d.show(history.locator('table').last());
  await d.waitVoice();

  await setNumber(d, estimate.getByLabel('Проект ПР'), 56, 'Исправьте часы этого квартала. Разработке нужно больше времени');
  await d.waitVoice();
  await d.click(estimate.getByRole('button', { name: 'Сохранить оценку' }));
  await expect(estimate).toBeHidden();
  await page.mouse.move(700, 120);
  const total = row.getByText('176 ч', { exact: true });
  await expect(total).toBeVisible({ timeout: 10_000 });
  await d.caption('Часы проекта обновились, нагрузка справа пересчиталась');
  await d.show(total);
  await d.waitVoice();

  await approveOnCamera(d, page, 'Нажмите «Утвердить» снова');

  await d.click(page.getByRole('button', { name: 'История' }), 'Откройте «История»');
  const historyDrawer = page.locator('.ant-drawer-open', { hasText: 'История ревизий сценария' });
  await expect(historyDrawer).toBeVisible({ timeout: 10_000 });
  await d.caption('Две последние ревизии: состав проектов и доступность команды по месяцам');
  await d.show(historyDrawer.locator('.ant-tag').first());
  await d.pause(1400);
  await d.show(historyDrawer.getByText('Доступность команды'));
  await d.pause(2200);
  await d.click(historyDrawer.locator('.ant-drawer-close'), 'Закройте историю');
  await expect(historyDrawer).toBeHidden();

  if (compareScenarioName) {
    await d.click(page.getByRole('button', { name: 'Сравнить' }), 'Нажмите «Сравнить», чтобы сверить с другим сценарием');
    const compareDrawer = page.locator('.ant-drawer-open', { hasText: 'Сравнение сценариев' });
    await expect(compareDrawer).toBeVisible({ timeout: 10_000 });
    const bSelect = compareDrawer.locator('.ant-select').nth(1);
    await d.click(bSelect, 'Выберите второй сценарий');
    await d.click(
      page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: compareScenarioName }),
    );
    await expect(compareDrawer.locator('.ant-tag', { hasText: 'B' })).toBeVisible({ timeout: 10_000 });
    await d.caption('Зелёным — что есть только в одном сценарии, красным — только в другом');
    await d.show(compareDrawer.locator('.ant-tag', { hasText: 'A' }).first());
    await d.pause(1800);
    await d.click(compareDrawer.locator('.ant-drawer-close'), 'Закройте сравнение');
    await expect(compareDrawer).toBeHidden();
  }

  const downloadPromise = page.waitForEvent('download');
  await d.click(page.getByRole('button', { name: 'Экспорт' }), 'Нажмите «Экспорт» — выгрузится весь сценарий');
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toContain('.xlsx');
  await d.caption('Файл называется по имени сценария');
  await d.show(page.locator('.ant-badge-status-text', { hasText: 'Утверждён' }));
  await d.pause(600);

  await d.caption('Готово', 2200);
  await d.save('scenario-review');
});
