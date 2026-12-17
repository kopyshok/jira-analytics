// Ролик «Как вести сценарий команды с группами»: «Команда Эта» (группы
// «Группа 1…4»), черновик сценария квартала — секции групп в списке задач,
// «Ресурс по группам» и «Переток внутри команды», «Группы проекта»: проект на две
// группы → «Общие проекты» → часы делятся между группами в «Оценке»;
// плашка «Без группы» блокирует «Утвердить» → карточка сотрудника → группа.
// В конце — всё изменённое возвращено, шапка снова на «Команда Альфа».
import { expect, test } from '@playwright/test';
import { ADMIN_STATE } from './admin.ts';
import { Director } from './director.ts';
import { Prep, setNumber, toTop } from './scenario-prep.ts';

// Демо-пользователь руководит «Командой Альфа»: менять чужой сценарий ему нельзя.
test.use({ storageState: ADMIN_STATE });

const TEAM = 'Команда Эта';
/** Проект Q4 2026 одной группы: 40 ч анализа и 120 ч разработки. */
const PROJECT = 'PRH-33226';
const PROJECT_HOURS = { analyst: 40, dev: 120, qa: 0 };
/** Как 160 часов делятся между двумя группами. */
const SPLIT = [{ analyst: 40, dev: 70 }, { analyst: 0, dev: 50 }];
/** Вторая группа проекта: в ней есть разработчики, но нет аналитика. */
const SECOND_GROUP = 'Группа 4';
const QUARTER = { team: TEAM, year: 2026, quarter: 4 };

interface Subgroup {
  id: string;
  name: string;
  sort_order: number;
}

interface TeamRegistryRow {
  name: string;
  has_subgroups: boolean;
  subgroups: Subgroup[];
}

interface UngroupedEmployee {
  employee_id: string;
  display_name: string;
  team: string;
}

interface ShareItem {
  subgroup_id: string;
  percent: number;
}

interface ShareRecord {
  valid_from: string | null;
  shares: ShareItem[];
}

interface ResourceEmployee {
  employee_id: string;
  display_name: string;
  role: string | null;
}

let scenarioId = '';
let targetAllocId = '';
let originalGroupId = '';
let newGroupId = '';
let subgroups: Subgroup[] = [];
let ungroupedId = '';
let ungroupedName = '';
let fabricated = false;
let originalShareRecord: ShareRecord | null = null;

// Данные готовим до открытия окна — запись идёт с момента создания страницы.
test.beforeAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: ADMIN_STATE,
  });
  const getJson = async <T,>(url: string): Promise<T> => {
    const res = await request.get(url);
    expect(res.ok(), url).toBeTruthy();
    return (await res.json()) as T;
  };

  const teamsRes = await request.put(`${api}/auth/me/teams`, { data: { teams: [TEAM], subgroups: [] } });
  expect(teamsRes.ok()).toBeTruthy();

  const registry = await getJson<TeamRegistryRow[]>(`${api}/teams/registry`);
  const teamRow = registry.find((t) => t.name === TEAM);
  expect(teamRow?.has_subgroups, `у команды ${TEAM} нет деления на группы`).toBeTruthy();
  subgroups = teamRow!.subgroups;
  expect(subgroups.length, `у команды ${TEAM} меньше двух групп`).toBeGreaterThan(1);

  const prep = await Prep.open(playwright, testInfo, ADMIN_STATE);
  const scenario = await prep.scenario(TEAM, 2026, 4);
  scenarioId = scenario.id;
  await prep.draft(scenario);
  const project = await prep.row(scenarioId, PROJECT);
  expect(project.subgroup_ids?.length, `у проекта ${PROJECT} должна быть одна группа`).toBe(1);
  targetAllocId = project.id;
  originalGroupId = project.subgroup_ids![0];
  newGroupId = subgroups.find((g) => g.name === SECOND_GROUP)!.id;
  await prep.close();

  // Сотрудник без группы в этом квартале — либо уже есть в демо-данных, либо
  // фабрикуем разрыв: снимаем единственную запись «с начала участия» у кого-то
  // из команды (восстановим её в afterAll).
  const ungrouped = await getJson<UngroupedEmployee[]>(
    `${api}/teams/ungrouped?teams=${encodeURIComponent(TEAM)}&year=2026&quarter=4`,
  );
  if (ungrouped.length > 0) {
    ungroupedId = ungrouped[0].employee_id;
    ungroupedName = ungrouped[0].display_name;
  } else {
    const resource = await getJson<{ employees: ResourceEmployee[] }>(
      `${api}/planning/scenarios/${scenarioId}/resource`,
    );
    for (const emp of resource.employees) {
      const history = await getJson<ShareRecord[]>(
        `${api}/teams/employees/${emp.employee_id}/subgroup-shares?team=${encodeURIComponent(TEAM)}`,
      );
      if (history.length === 1 && history[0].valid_from === null) {
        originalShareRecord = history[0];
        ungroupedId = emp.employee_id;
        ungroupedName = emp.display_name;
        break;
      }
    }
    expect(ungroupedId, 'не нашлось сотрудника для демонстрации «без группы»').toBeTruthy();
    const del = await request.delete(
      `${api}/teams/employees/${ungroupedId}/subgroup-shares?team=${encodeURIComponent(TEAM)}`,
    );
    expect(del.ok()).toBeTruthy();
    fabricated = true;
  }

  await request.dispose();
});

test.afterAll(async ({ playwright }, testInfo) => {
  const api = `${String(testInfo.config.metadata.backendUrl)}/api/v1`;
  const request = await playwright.request.newContext({
    storageState: ADMIN_STATE,
  });

  const prep = await Prep.open(playwright, testInfo, ADMIN_STATE);
  const current = targetAllocId ? (await prep.row(scenarioId, PROJECT)).subgroup_ids ?? [] : [];
  if (current.length > 1) {
    await prep.call('PUT', `/backlog/project-groups/${PROJECT}`, { ...QUARTER, subgroup_ids: [originalGroupId], previous: current });
    await prep.estimate(PROJECT, { ...QUARTER, scenario: scenarioId }, PROJECT_HOURS);
  }
  if (ungroupedId) {
    if (fabricated && originalShareRecord) {
      await request.put(`${api}/teams/employees/${ungroupedId}/subgroup-shares`, {
        data: { team: TEAM, valid_from: originalShareRecord.valid_from, shares: originalShareRecord.shares },
      });
    } else if (!fabricated) {
      // Видео само завело запись «с начала участия» через карточку — снимаем её,
      // сотрудник снова без группы, как было изначально.
      await request.delete(
        `${api}/teams/employees/${ungroupedId}/subgroup-shares?team=${encodeURIComponent(TEAM)}`,
      );
    }
  }
  // Ролик возвращал сценарий в черновик — снова утверждаем, как было в демо-базе.
  if (scenarioId) await prep.approve(scenarioId);
  await prep.close();
  await request.dispose();
});

test('scenario-groups', async ({ page }) => {
  const d = new Director(page);
  await d.install();
  await d.open(`/planning?scenario=${scenarioId}`, 'Как вести сценарий команды с группами');

  const headerTeam = page.locator('[data-tour="header-team"]');
  await expect(headerTeam).toContainText(TEAM, { timeout: 20_000 });
  const backlogCard = page.locator('.ant-card', { hasText: 'Элементы бэклога' });
  await expect(backlogCard).toBeVisible({ timeout: 20_000 });
  await d.pause(1000);
  await d.poster();
  await d.pause(1700);

  await d.caption(`Шапка — «${TEAM}»: у неё несколько групп`);
  await d.show(headerTeam);
  await d.pause(2200);

  // Таблица ресурса над вкладками сворачивается, как только страницу прокрутили вниз, —
  // показываем её, пока страница наверху, а перед повторным показом возвращаемся наверх.
  const resourceGroups = page.locator('[data-tour="planning-resource-subgroups"]');
  await expect(resourceGroups).toBeVisible({ timeout: 10_000 });
  await d.caption('«Ресурс по группам» — часы на бэклог по каждой из них');
  await d.show(resourceGroups);
  await d.pause(2400);

  const flowLine = page.locator('[data-tour="planning-subgroup-flow"]');
  if (await flowLine.count()) {
    await d.caption('«Переток внутри команды» — кто кому отдал часы, а кто получил');
    await d.show(flowLine);
    await d.pause(1900);
  }

  const sectionHeader = backlogCard.locator('[data-tour="planning-subgroup-section"]').first();
  await expect(sectionHeader).toBeVisible({ timeout: 15_000 });
  await d.caption('Список проектов разбит по группам команды');
  await d.show(sectionHeader);
  await d.pause(2400);

  const row = page.locator(`[data-flip-wrapper][data-alloc-id="${targetAllocId}"]`);
  await expect(row).toBeVisible();
  await row.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  await d.pause(600);
  const groupName = (id: string) => subgroups.find((g) => g.id === id)!.name;
  await d.click(
    row.getByRole('button', { name: `Группы проекта ${PROJECT}` }),
    'Проект ведут две группы? Нажмите на группу в его строке',
  );
  const groups = page.locator('.ant-modal', { hasText: 'Группы проекта' });
  await expect(groups).toBeVisible();
  await d.waitVoice();
  await d.click(groups.locator('label.ant-checkbox-wrapper', { hasText: groupName(newGroupId) }), `Добавьте вторую группу — «${groupName(newGroupId)}»`);
  await d.waitVoice();
  await d.click(groups.getByRole('button', { name: 'Сохранить' }), 'Сохраните выбор');
  await expect(groups).toBeHidden();
  await page.mouse.move(700, 120);

  const shared = backlogCard.locator('[data-tour="planning-subgroup-section"]', { hasText: 'Общие проекты' });
  await expect(shared).toBeVisible({ timeout: 15_000 });
  await toTop(d, shared);
  await d.caption('Проект перешёл в секцию «Общие проекты»');
  await d.show(shared);
  await d.waitVoice();

  // Часы общего проекта делятся между группами.
  await d.click(row.getByRole('button', { name: `Оценка команды ${PROJECT}` }), 'Теперь разделите часы. Нажмите «Оценка»');
  const estimate = page.locator('.ant-modal', { hasText: 'Оценка проекта на квартал' });
  await expect(estimate).toBeVisible();
  const order = subgroups.map((g) => g.id).filter((id) => id === originalGroupId || id === newGroupId);
  for (const [i, id] of order.entries()) {
    const name = groupName(id);
    await setNumber(d, estimate.getByLabel(`${name} АН`, { exact: true }), SPLIT[i].analyst, i ? 'Затем второй. Если работ нет, поставьте ноль' : 'Введите часы первой группы');
    await setNumber(d, estimate.getByLabel(`${name} ПР`, { exact: true }), SPLIT[i].dev);
  }
  const sum = estimate.getByText(/Итого по проекту/);
  await expect(sum).toContainText('160');
  await d.caption('Сумма по группам — это и есть часы проекта');
  await d.show(sum);
  await d.waitVoice();
  await d.click(estimate.getByRole('button', { name: 'Сохранить оценку' }));
  await expect(estimate).toBeHidden();
  await page.mouse.move(700, 120);

  const roleCard = page.locator('.ant-card', { hasText: 'Ресурс по ролям' });
  await d.caption('Каждой группе досталась своя часть часов');
  await d.show(roleCard);
  await d.pause(1800);

  const peopleCard = page.locator('.ant-card', { hasText: 'По сотрудникам' });
  const sharedTag = peopleCard.locator('.ant-tag', { hasText: /^(общий|в группе)/ });
  if (await sharedTag.count()) {
    await d.caption('Сотрудник может делить время между несколькими группами');
    await d.show(sharedTag.first());
    await d.pause(2000);
  }

  const alert = page.locator('.ant-alert', { hasText: 'сценарий нельзя утвердить' });
  await expect(alert).toBeVisible({ timeout: 10_000 });
  await d.caption('Пока у кого-то из команды нет группы — утвердить сценарий нельзя');
  await toTop(d, alert, 150);
  await d.show(alert);
  await d.waitVoice();

  const approveWrap = page.locator('span', { has: page.locator('[data-tour="planning-approve"]') });
  await approveWrap.hover();
  await d.pause(500);
  const tooltip = page.locator('.ant-tooltip:visible', { hasText: 'Сначала проставьте группы' });
  await expect(tooltip).toBeVisible({ timeout: 5_000 });
  await d.caption('Кнопка «Утвердить» подскажет, кого именно поправить');
  await d.show(tooltip);
  await d.waitVoice();
  await d.pause(800);
  await page.mouse.move(700, 500);

  const nameLink = alert.getByText(ungroupedName, { exact: true });
  await d.click(nameLink, `Нажмите на имя «${ungroupedName}»`);
  const drawer = page.locator('.ant-drawer-open');
  await expect(drawer).toBeVisible({ timeout: 10_000 });
  await d.caption('Откроется карточка сотрудника');
  await d.pause(1200);

  const noGroupTag = drawer.locator('.ant-tag', { hasText: 'без группы' });
  await expect(noGroupTag).toBeVisible({ timeout: 10_000 });
  await d.show(noGroupTag);
  await d.pause(1800);

  await d.click(drawer.getByRole('button', { name: 'Перевести в группу' }).first(), 'Нажмите «Перевести в группу»');
  const modal = page.locator('.ant-modal', { hasText: 'Перевести в группу' });
  await expect(modal).toBeVisible();
  await d.click(modal.locator('.ant-select'), 'Выберите группу');
  await d.click(page.locator('.ant-select-dropdown:visible .ant-select-item-option', { hasText: subgroups[0].name }));
  await d.click(modal.getByRole('button', { name: 'Сохранить' }));
  await expect(modal).toBeHidden();
  await page.mouse.move(700, 500);

  await d.caption('Группа заведена — сотрудник больше не мешает утверждению');
  await d.show(drawer);
  await d.pause(1800);

  await d.click(drawer.locator('.ant-drawer-close'), 'Закройте карточку сотрудника');
  await expect(drawer).toBeHidden();
  await page.mouse.move(700, 500);

  // Если в демо-данных без группы был только этот один человек — плашка
  // исчезнет и «Утвердить» станет доступна; если были и другие — плашка
  // останется, но уже с меньшим числом, и это тоже честный результат показать.
  const approveButton = page.locator('[data-tour="planning-approve"]');
  const approveEnabled = await expect(approveButton)
    .toBeEnabled({ timeout: 8_000 })
    .then(() => true)
    .catch(() => false);
  if (approveEnabled) {
    await d.caption('Группы у всех есть — «Утвердить» стала доступна');
    await d.show(approveButton);
  } else {
    await d.caption('Плашка обновилась — этот человек в списке больше не мешает');
    await d.show(alert);
  }
  await d.pause(2400);

  const downloadPromise = page.waitForEvent('download');
  await d.click(page.getByRole('button', { name: 'Экспорт' }), 'В «Экспорте» у команды с группами есть колонка «Группа»');
  await downloadPromise;
  await d.waitVoice();
  await page.mouse.move(700, 500);

  await d.caption('Готово', 2200);
  await d.save('scenario-groups');
});
