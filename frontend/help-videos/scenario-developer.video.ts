// Ролик «Как назначить разработчика в сценарии»: утверждённый сценарий квартала
// возвращаем в черновик → в строке проекта назначаем аналитика и разработчика (группы
// «Из Jira / Моя команда / Другие команды», загрузка %, взаимная блокировка) →
// «Утвердить» → «Диаграмма» → «Распределить» → разработчик сам встал на фазу
// «Разработка» этого же проекта.
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';
import { phaseBar } from './rp-setup.ts';
import { approveOnCamera, Prep } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
/** Проект с часами анализа и разработки в сценарии Q4 2026. */
const PROJECT = 'PRH-33428';

type Candidate = { employee_id: string; display_name: string; role: string | null };
type CandidateGroup = { key: string; label: string; employees: Candidate[] };

let scenarioId = '';
let allocId = '';
let backlogItemId = '';
let analyst: Candidate | undefined;
let dev: Candidate | undefined;

// Данные готовим до открытия окна: запись идёт с момента создания страницы,
// подготовка внутри теста дала бы секунды тёмного экрана в начале ролика.
test.beforeAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  await prep.header(TEAM, 2026, 4);
  // Выбирать людей можно только в черновике — утверждённый возвращаем на время видео,
  // в конце снова утвердим (см. test ниже).
  const scenario = await prep.scenario(TEAM, 2026, 4);
  scenarioId = scenario.id;
  await prep.draft(scenario);
  const alloc = await prep.row(scenarioId, PROJECT);
  allocId = alloc.id;
  backlogItemId = alloc.backlog_item_id;

  // Снимаем текущих аналитика и разработчика строки — в ролике их выбирают заново.
  const people = alloc as typeof alloc & { assignee_employee_id: string | null; developer_employee_id: string | null };
  for (const [path, field] of [['assignee', 'assignee_employee_id'], ['developer', 'developer_employee_id']] as const) {
    if (!people[field]) continue;
    await prep.call('PATCH', `/planning/scenarios/${scenarioId}/allocations/${allocId}/${path}`, {
      [field]: null, previous: people[field],
    });
  }

  const analystGroups = await prep.call<CandidateGroup[]>(
    'GET',
    `/planning/scenarios/${scenarioId}/assignee-candidates?backlog_item_id=${backlogItemId}&phase=analyst`,
  );
  const analysts = analystGroups.filter((g) => g.key !== 'other').flatMap((g) => g.employees);
  analyst = analysts.find((e) => e.role?.toLowerCase() === 'analyst') ?? analysts[0];
  expect(analyst, 'в команде некого назначить аналитиком').toBeTruthy();

  const devGroups = await prep.call<CandidateGroup[]>(
    'GET',
    `/planning/scenarios/${scenarioId}/assignee-candidates?backlog_item_id=${backlogItemId}&phase=dev`,
  );
  const devTeam = devGroups.find((g) => g.key === 'team')?.employees ?? [];
  dev =
    devTeam.find((e) => e.role?.toLowerCase() === 'dev' && e.employee_id !== analyst!.employee_id) ??
    devTeam.find((e) => e.employee_id !== analyst!.employee_id);
  expect(dev, 'в команде некого назначить разработчиком').toBeTruthy();

  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  await prep.approve(scenarioId);
  await prep.header(TEAM, 2026, 3);
  await prep.close();
});

test('scenario-developer', async ({ page }) => {
  const analystSurname = analyst!.display_name.split(' ')[0];
  const devSurname = dev!.display_name.split(' ')[0];

  const d = new Director(page);
  await d.install();
  await d.open(`/planning?scenario=${scenarioId}`, 'Как назначить разработчика в сценарии');

  const row = page.locator(`[data-flip-wrapper][data-alloc-id="${allocId}"]`);
  await expect(row).toBeVisible({ timeout: 20_000 });
  await d.pause(800);
  await d.poster();
  await d.pause(1500);

  const scenarioCard = page.locator('.ant-card', { hasText: 'Черновик' }).first();
  await d.caption('Сценарий квартала пока в черновике — можно назначать людей');
  await d.show(scenarioCard);
  await d.pause(2200);

  await row.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  await d.pause(900);

  const personSelect = (label: string) =>
    row.locator('.ant-select', { has: page.locator(`[aria-label="${label}"]`) }).first();
  const analystSelect = personSelect('Аналитик');
  const devSelect = personSelect('Разработчик');
  const dropdown = page.locator('.ant-select-dropdown:visible');

  await d.click(analystSelect, 'Назначьте аналитика — кто ведёт анализ проекта');
  await expect(dropdown.locator('.ant-select-item-option').first()).toBeVisible({ timeout: 20_000 });
  await d.caption('Список поделён на группы: «Из Jira», «Моя команда», «Другие команды»');
  await d.show(dropdown.locator('.rc-virtual-list'));
  await d.pause(2200);
  await page.keyboard.type(analystSurname, { delay: 100 });
  await d.pause(500);
  const analystOption = dropdown.locator('.ant-select-item-option', { hasText: analyst!.display_name });
  await d.caption('У каждого видна роль и загрузка за квартал');
  await d.show(analystOption);
  await d.pause(2000);
  await d.click(analystOption);
  await expect(analystSelect).toContainText(analyst!.display_name);
  await page.mouse.move(700, 120);

  await d.caption('Аналитик назначен — теперь очередь разработчика');
  await d.show(analystSelect);
  await d.pause(2000);

  await d.click(devSelect, 'Теперь — разработчика');
  await expect(dropdown.locator('.ant-select-item-option').first()).toBeVisible({ timeout: 20_000 });
  await page.keyboard.type(analystSurname, { delay: 100 });
  const busy = dropdown.locator('.ant-select-item-option-disabled', { hasText: 'уже аналитик этой задачи' });
  await expect(busy).toBeVisible();
  await d.caption('Один человек не может быть и аналитиком, и разработчиком проекта');
  await d.show(busy);
  await d.pause(600);
  await d.waitVoice();
  await page.keyboard.press('Control+A');
  await page.keyboard.type(devSurname, { delay: 100 });
  await d.pause(500);
  const devOption = dropdown.locator('.ant-select-item-option', { hasText: dev!.display_name });
  await d.click(devOption, 'Выберите разработчика');
  await expect(devSelect).toContainText(dev!.display_name);
  await page.mouse.move(700, 120);

  await d.caption('Разработчик проекта назначен');
  await d.show(devSelect);
  await d.pause(1600);

  // Сортировка — только вид на экране: щелчок по заголовку колонки, три щелчка — круг.
  await d.waitVoice();
  const sortHeader = page.locator('span[role="button"][title^="Сортировать"]', { hasText: 'Аналитик' });
  await d.click(sortHeader, 'Щёлкните по заголовку «Аналитик» — список по алфавиту');
  await page.mouse.move(700, 120);
  await d.pause(600);
  await d.click(sortHeader, 'Второй щелчок — в обратном порядке');
  await page.mouse.move(700, 120);
  await d.pause(600);
  await d.click(sortHeader, 'Третий — порядок сбрасывается');
  await page.mouse.move(700, 120);
  await d.waitVoice();

  const roleCard = page.locator('.ant-card', { hasText: 'Ресурс по ролям' });
  await d.caption('Часы разработки сразу учтены в ресурсе команды');
  await d.show(roleCard);
  await d.pause(2200);

  await approveOnCamera(d, page);

  await d.click(page.getByRole('button', { name: 'Диаграмма' }), 'Откройте «Диаграмма»');
  await expect(page.locator('[data-tour="rp-gantt"]')).toBeVisible({ timeout: 20_000 });
  await d.pause(900);

  await d.click(page.locator('[data-tour="rp-distribute"]'), 'Нажмите «Распределить»');
  await expect(page.locator('.ant-tag', { hasText: /^Готово$/ })).toBeVisible({ timeout: 30_000 });
  await d.pause(1400);

  const bar = phaseBar(page, { backlog_item_id: backlogItemId, phase: 'dev', part_number: 1 });
  await expect(bar).toBeVisible({ timeout: 20_000 });
  await d.click(bar, 'Откройте фазу «Разработка» этого проекта');
  const drawer = page.locator('.ant-drawer-open .ant-drawer-section');
  await expect(drawer).toBeVisible();
  const employeeField = drawer
    .locator('.ant-descriptions-row')
    .filter({ has: page.locator('.ant-descriptions-item-label', { hasText: /^Сотрудник$/ }) });
  await expect(employeeField).toContainText(dev!.display_name, { timeout: 15_000 });

  await d.caption('Разработчик из сценария сам стал исполнителем разработки');
  await d.show(employeeField);
  await d.pause(3400);

  await d.caption('Готово', 2200);
  await d.save('scenario-developer');
});
