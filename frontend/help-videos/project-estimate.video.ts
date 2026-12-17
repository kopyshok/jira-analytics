// Ролик «Как оценить проект и задать результат квартала»: черновик сценария → «Оценка» в строке
// проекта → часы прошлых кварталов → часы по ролям → проект отмечен галочкой → «Результат» →
// «Сдать в квартале», выбран Delivery (тогда описание не обязательно) → «Только работы» →
// сводка «Результаты квартала». Черновик — сценарий Q4, возвращённый в работу через API;
// в afterAll он снова утверждён.
import { expect, test } from '@playwright/test';
import { Director } from './director.ts';
import { Prep, setNumber } from './scenario-prep.ts';

const TEAM = 'Команда Альфа';
/** Проект с планом и фактом прошлых кварталов; в сценарий Q4 ещё не включён. */
const PROJECT = 'PRH-33067';
const DELIVERY = 'PRE-121738';

let scenarioId = '';
let allocId = '';

test.beforeAll(async ({ playwright }, testInfo) => {
  const prep = await Prep.open(playwright, testInfo);
  await prep.header(TEAM, 2026, 4);
  const scenario = await prep.scenario(TEAM, 2026, 4);
  scenarioId = scenario.id;
  await prep.draft(scenario);
  await prep.stage(DELIVERY, TEAM, 'delivery');
  const row = await prep.row(scenarioId, PROJECT);
  allocId = row.id;
  if (row.included) await prep.include(scenarioId, allocId, false);
  await prep.close();
});

test.afterAll(async ({ playwright }, testInfo) => {
  if (!allocId) return;
  const prep = await Prep.open(playwright, testInfo);
  await prep.include(scenarioId, allocId, false);
  await prep.approve(scenarioId);
  await prep.header(TEAM, 2026, 3);
  await prep.close();
});

test('project-estimate', async ({ page }) => {
  const d = new Director(page);
  await d.install();
  await d.open(`/planning?scenario=${scenarioId}`, 'Как оценить проект и задать результат квартала');

  const row = page.locator(`[data-flip-wrapper][data-alloc-id="${allocId}"]`);
  await expect(row).toBeVisible({ timeout: 20_000 });
  await d.pause(900);
  await d.poster();
  await d.pause(800);

  const toRow = async () => {
    await row.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'smooth' }));
    await d.pause(800);
  };
  await toRow();
  await d.caption('В сценарии строка — это проект целиком');
  await d.show(row);
  await d.pause(400);

  // === Оценка ===
  await d.click(row.getByRole('button', { name: `Оценка команды ${PROJECT}` }), 'Сколько часов нужно в этом квартале? Нажмите «Оценка»');
  const estimate = page.locator('.ant-modal', { hasText: 'Оценка проекта на квартал' });
  const history = estimate.getByRole('region', { name: 'Часы проекта по кварталам' });
  await expect(history).toBeVisible({ timeout: 15_000 });
  await d.caption('Ниже — прошлые кварталы: план команды и списанные часы');
  await d.show(history.locator('table').last());
  await d.pause(900);
  await d.waitVoice();
  await setNumber(d, estimate.getByLabel('Проект АН'), 24, 'Впишите часы по ролям: анализ');
  await setNumber(d, estimate.getByLabel('Проект ПР'), 40, 'Разработка');
  await setNumber(d, estimate.getByLabel('Проект ТС'), 12, 'Тестирование');
  await d.caption('Считайте только работу своей команды и только этот квартал');
  await d.show(estimate.getByText(/Итого\s*76/).first());
  await d.waitVoice();
  await d.click(estimate.getByRole('button', { name: 'Сохранить оценку' }), 'Сохраните оценку');
  await expect(estimate).toBeHidden({ timeout: 15_000 });
  await page.mouse.move(700, 120);

  // === В план ===
  await toRow();
  await d.click(row.getByRole('checkbox'), 'Отметьте проект — он войдёт в план квартала');
  await expect(row.getByRole('checkbox')).toBeChecked({ timeout: 10_000 });
  await page.mouse.move(700, 120);
  await d.pause(900);
  await toRow();

  // === Результат ===
  const resultButton = row.getByRole('button', { name: /^Результат/ });
  await d.click(resultButton, 'Теперь решите, что будет сдано. Нажмите «Результат»');
  const result = page.locator('.ant-modal', { hasText: 'Результат квартала' });
  await expect(result).toBeVisible();
  await d.caption('«Только работы» — часы в плане, но сдавать ничего не обещаете');
  await d.show(result.locator('.ant-radio-button-wrapper', { hasText: 'Только работы' }));
  await d.pause(500);
  await d.click(result.locator('.ant-radio-button-wrapper', { hasText: 'Сдать в квартале' }), '«Сдать в квартале» — команда берёт обязательство');
  await d.click(result.locator('.ant-checkbox-wrapper', { hasText: DELIVERY }), 'Отметьте Delivery — эпик, который нужно закрыть');
  await d.caption('Описание тогда не обязательно. Без Delivery опишите результат словами');
  await d.show(result.locator('label', { hasText: 'Что будет готово к концу квартала' }));
  await d.pause(600);
  await d.waitVoice();
  await d.click(result.getByRole('button', { name: 'Сохранить' }), 'Сохраните');
  await expect(result).toBeHidden({ timeout: 10_000 });
  await page.mouse.move(700, 120);
  await d.caption('В строке проекта теперь виден результат');
  await d.show(row.getByRole('button', { name: /^Результат · Сдать/ }));
  await d.waitVoice();

  const summary = page.getByText('Результаты квартала', { exact: true }).locator('xpath=..');
  await summary.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  await d.pause(800);
  await d.caption('Сверху — итог по всему сценарию: сколько проектов к сдаче');
  await d.show(summary);
  await d.pause(800);
  await d.caption('Закроется эпик в Jira до конца квартала — обязательство выполнено');
  await d.pause(800);
  await d.waitVoice();

  await d.caption('Готово', 2200);
  await d.save('project-estimate');
});
