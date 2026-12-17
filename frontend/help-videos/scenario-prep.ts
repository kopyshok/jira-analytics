// Подготовка данных для роликов «Сценариев» и «Целевых задач»: оценки команды по проектам,
// черновик из утверждённого сценария, этапы проектов. Всё пишется в копию демо-базы.
import { expect, type APIRequestContext, type Locator, type Page, type PlaywrightWorkerArgs, type TestInfo } from '@playwright/test';
import type { Director } from './director.ts';

export interface Scenario {
  id: string;
  name: string;
  team: string | null;
  year: number | null;
  quarter: string | null;
  status: 'draft' | 'approved';
}

export interface Alloc {
  id: string;
  backlog_item_id: string;
  issue_id: string | null;
  jira_key: string | null;
  title: string;
  included: boolean;
  subgroup_ids: string[] | null;
}

export type Hours = { analyst: number; dev: number; qa: number };
export type Quarter = { team: string; year: number; quarter: number; scenario?: string };

export class Prep {
  private constructor(private readonly request: APIRequestContext, private readonly base: string) {}

  static async open(playwright: PlaywrightWorkerArgs['playwright'], info: TestInfo, storageState?: string): Promise<Prep> {
    const request = await playwright.request.newContext({
      storageState: storageState ?? (info.project.use.storageState as string),
    });
    return new Prep(request, `${String(info.config.metadata.backendUrl)}/api/v1`);
  }

  async call<T>(method: 'GET' | 'PUT' | 'POST' | 'PATCH' | 'DELETE', path: string, data?: unknown): Promise<T> {
    const res = await this.request.fetch(`${this.base}${path}`, { method, data });
    expect(res.ok(), `${method} ${path}: ${res.status()} ${await res.text()}`).toBeTruthy();
    return (await res.json()) as T;
  }

  close(): Promise<void> {
    return this.request.dispose();
  }

  /** Команда и квартал в шапке. */
  async header(team: string, year: number, quarter: number): Promise<void> {
    await this.call('PUT', '/auth/me/teams', { teams: [team], subgroups: [] });
    await this.call('PUT', '/users/me/period', { year, quarter });
  }

  async scenario(team: string, year: number, quarter: number): Promise<Scenario> {
    const all = await this.call<Scenario[]>('GET', `/planning/scenarios?teams=${encodeURIComponent(team)}`);
    const found = all.find((s) => s.team === team && s.year === year && s.quarter === `Q${quarter}`);
    expect(found, `нет сценария ${team} Q${quarter} ${year}`).toBeTruthy();
    return found!;
  }

  allocations(scenarioId: string): Promise<Alloc[]> {
    return this.call('GET', `/planning/scenarios/${scenarioId}/allocations`);
  }

  async row(scenarioId: string, key: string): Promise<Alloc> {
    const found = (await this.allocations(scenarioId)).find((a) => a.jira_key === key);
    expect(found, `нет проекта ${key} в сценарии`).toBeTruthy();
    return found!;
  }

  include(scenarioId: string, allocId: string, included: boolean): Promise<unknown> {
    return this.call('PATCH', `/planning/scenarios/${scenarioId}/allocations/${allocId}`, { included });
  }

  /**
   * Черновик, который можно утвердить. Демо-сценарии утверждены ещё по эпикам: после возврата
   * в черновик эпики складываются в проекты, а закрытые проекты и эпики без проекта в бэклоге
   * утвердить нельзя — снимаем их отметки до съёмки.
   */
  async draft(scenario: Scenario): Promise<void> {
    const { status } = await this.call<Scenario>('GET', `/planning/scenarios/${scenario.id}`);
    if (status === 'approved') await this.call('POST', `/planning/scenarios/${scenario.id}/revert-to-draft`);
    const backlog = await this.call<{ jira_key: string | null; project_priorities?: Record<string, unknown> | null }[]>(
      'GET', '/backlog?view=active',
    );
    const open = new Set(backlog.filter((r) => r.project_priorities && scenario.team! in r.project_priorities).map((r) => r.jira_key));
    for (const a of await this.allocations(scenario.id)) {
      if (a.included && !open.has(a.jira_key)) await this.include(scenario.id, a.id, false);
    }
    // Своих тестировщиков в демо-командах нет: часы тестирования даёт внешняя команда.
    await this.call('PATCH', `/planning/scenarios/${scenario.id}`, { external_qa_hours: 160 });
  }

  async approve(scenarioId: string): Promise<void> {
    const { status } = await this.call<Scenario>('GET', `/planning/scenarios/${scenarioId}`);
    if (status !== 'approved') await this.call('POST', `/planning/scenarios/${scenarioId}/approve`, {});
  }

  /** Оценка команды по проекту на квартал (со сценарием — только для этого черновика). */
  async estimate(key: string, at: Quarter, hours: Hours): Promise<void> {
    const query = new URLSearchParams({ team: at.team, year: String(at.year), quarter: String(at.quarter) });
    if (at.scenario) query.set('scenario', at.scenario);
    const saved = await this.call<Record<string, { version?: string }>>('GET', `/backlog/team-estimates?${query}`);
    await this.call('PUT', `/backlog/team-estimates/${key}`, {
      ...at, version: saved[key]?.version ?? null, hours: { ...hours, opo: 0 },
    });
  }

  /** Отметить эпик команды как самостоятельный Delivery (или Discovery). */
  async stage(key: string, team: string, kind: 'delivery' | 'discovery'): Promise<void> {
    const { items } = await this.call<{ items: { key: string; kind: string | null; version: string | null }[] }>(
      'GET', `/backlog/stages?team=${encodeURIComponent(team)}`,
    );
    const epic = items.find((i) => i.key === key);
    expect(epic, `нет эпика ${key} у команды ${team}`).toBeTruthy();
    if (epic!.kind === kind) return;
    await this.call('PUT', `/backlog/stages/${key}`, { team, kind, standalone: true, version: epic!.version });
  }

  /** Результат квартала: сдать указанный Delivery (эпик уже отмечен через stage). */
  async deliver(scenarioId: string, team: string, projectKey: string, epicKey: string): Promise<void> {
    const rows = await this.call<Record<string, { key: string; version: string | null; options: { id: string; key: string }[] }>>(
      'GET', `/planning/scenarios/${scenarioId}/results`,
    );
    const [allocId, row] = Object.entries(rows).find(([, r]) => r.key === projectKey) ?? [];
    const epic = row?.options.find((o) => o.key === epicKey);
    expect(epic, `${projectKey}: нет Delivery ${epicKey} для результата`).toBeTruthy();
    await this.call('PUT', `/planning/scenarios/${scenarioId}/results/${allocId}`, {
      team, approved: false, version: row!.version, mode: 'deliver', goal: '', ids: [epic!.id],
    });
  }
}

/** Заменить число в поле часов на виду у зрителя. */
export async function setNumber(d: Director, input: Locator, value: number, caption?: string): Promise<void> {
  await d.click(input, caption);
  await input.press('Control+A');
  await input.pressSequentially(String(value), { delay: 110 });
  await d.pause(400);
}

/** «Утвердить» → окно «Утвердить результаты квартала?» → подтверждение → статус «Утверждён». */
export async function approveOnCamera(d: Director, page: Page, caption = 'Нажмите «Утвердить»'): Promise<void> {
  await d.click(page.locator('[data-tour="planning-approve"]'), caption);
  const confirm = page.locator('.ant-modal-confirm', { hasText: 'Утвердить результаты квартала?' });
  await expect(confirm).toBeVisible({ timeout: 15_000 });
  await d.caption('Сервис покажет, что команда обещает сдать по каждому проекту');
  await d.show(confirm.locator('.ant-modal-confirm-content'));
  await d.waitVoice();
  await d.click(confirm.getByRole('button', { name: 'Утвердить', exact: true }), 'Проверьте список и подтвердите');
  const celebration = page.locator('[data-testid="approve-celebration"]');
  await expect(celebration).toBeVisible({ timeout: 15_000 });
  await expect(celebration).toBeHidden({ timeout: 5_000 });
  await expect(page.locator('.ant-badge-status-text', { hasText: 'Утверждён' })).toBeVisible({ timeout: 15_000 });
}

/**
 * Поставить элемент сценария под липкую строку ресурса. Просто «по центру» нельзя: у самого верха
 * страницы таблица ресурса разворачивается и сдвигает список вниз.
 */
export async function toTop(d: Director, loc: Locator, offset = 190): Promise<void> {
  await loc.evaluate((el, top) => {
    el.style.scrollMarginTop = `${top}px`;
    el.scrollIntoView({ block: 'start', behavior: 'smooth' });
    // Таблица проектов могла остаться прокрученной вбок — возвращаем к названиям.
    for (let p = el.parentElement; p; p = p.parentElement) if (p.scrollLeft) p.scrollLeft = 0;
  }, offset);
  await d.pause(1500);
}
