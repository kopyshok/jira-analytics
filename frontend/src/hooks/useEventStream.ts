import { useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { EVENTS_STREAM_URL, tabId, type GlobalEvent } from '../api/events';
import { useAuth } from './useAuth';

/**
 * Подключается к SSE-потоку /events/stream и инвалидирует кэши TanStack Query
 * по entity_changed событиям. Подключается один раз при монтировании AppLayout
 * и только если пользователь залогинен (иначе будет 401-спам).
 * При потере соединения переподключается через 5 секунд.
 *
 * Аутентификация через httpOnly cookie + EventSource(..., { withCredentials: true }).
 */
export function useEventStream() {
  const qc = useQueryClient();
  const { user } = useAuth();
  const esRef = useRef<EventSource | null>(null);
  const retryRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!user) return;
    let destroyed = false;

    function connect() {
      if (destroyed) return;
      const es = new EventSource(EVENTS_STREAM_URL, { withCredentials: true });
      esRef.current = es;

      es.onmessage = (e) => {
        if (!e.data || !e.data.trim()) return;
        try {
          const event = JSON.parse(e.data) as GlobalEvent;
          handleEvent(event, qc);
        } catch {
          /* ignore malformed */
        }
      };

      es.onerror = () => {
        es.close();
        esRef.current = null;
        if (!destroyed) {
          retryRef.current = setTimeout(connect, 5000);
        }
      };
    }

    connect();

    return () => {
      destroyed = true;
      if (retryRef.current) clearTimeout(retryRef.current);
      esRef.current?.close();
      esRef.current = null;
    };
  }, [qc, user]);
}

function handleEvent(event: GlobalEvent, qc: ReturnType<typeof useQueryClient>) {
  switch (event.type) {
    case 'entity_changed': {
      if (event.allocation_change) {
        const { scenario_id, tab_id } = event.allocation_change;
        // Автор уже получает строку в ответе. Остальные вкладки сверяют
        // только этот сценарий, без повторного запроса ресурса и справочников.
        if (tab_id !== tabId) {
          qc.invalidateQueries({ queryKey: ['planning', 'allocations', scenario_id] });
          qc.invalidateQueries({ queryKey: ['planning', 'results', scenario_id] });
          qc.invalidateQueries({ queryKey: ['backlog', 'project-quarters'] });
          qc.invalidateQueries({ queryKey: ['backlog', 'team-estimates'], predicate: q => q.queryKey[5] === scenario_id });
          qc.invalidateQueries({ queryKey: ['project-plan'] });
        }
        // Отметка впервые сделала ресурсный план устаревшим: это видно и автору.
        if (event.entities?.includes('resource_planning')) invalidateForEntity('resource_planning', qc);
        break;
      }
      // Автор уже обновил свой экран тем же набором (см. useSetBacklogIncluded).
      if (event.tab_id === tabId) break;
      invalidateForEntities(event.entities ?? (event.entity ? [event.entity] : []), qc);
      break;
    }
    case 'pipeline_done':
      qc.invalidateQueries({ queryKey: ['planning', 'results'] });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['sync', 'runs'] });
      qc.invalidateQueries({ queryKey: ['sync', 'status'] });
      break;
    case 'stage_done':
      qc.invalidateQueries({ queryKey: ['sync', 'runs'] });
      break;
    default:
      break;
  }
}

type Invalidator = Pick<ReturnType<typeof useQueryClient>, 'invalidateQueries'>;

/** Обновить всё, что зависит от изменённых областей, — каждый список один раз.
 *  У областей общие списки, а повторная отметка обрывает начатую загрузку
 *  и запускает её заново: после одного изменения экран читался дважды. */
export function invalidateForEntities(entities: string[], qc: Invalidator) {
  const done = new Set<string>();
  const once: Invalidator = {
    invalidateQueries: (filters, options) => {
      const id = JSON.stringify(filters);
      if (done.has(id)) return Promise.resolve();
      done.add(id);
      return qc.invalidateQueries(filters, options);
    },
  };
  entities.forEach((e) => invalidateForEntity(e, once));
}

export function invalidateForEntity(entity: string, qc: Invalidator) {
  switch (entity) {
    case 'issues':
      qc.invalidateQueries({ queryKey: ['planning', 'results'] });
      // Открытые сценарий, ресурсный план и диаграмма строятся из задач; весь ['planning'] не трогаем — шторм после синхронизации.
      for (const key of ['scenario', 'allocations']) {
        qc.invalidateQueries({ queryKey: ['planning', key] });
      }
      qc.invalidateQueries({ queryKey: ['resource-plans'] });
      qc.invalidateQueries({ queryKey: ['gantt'] });
      for (const key of ['projects', 'projects-portfolio', 'project-detail', 'dashboard-categories', 'dashboard-norm-work']) {
        qc.invalidateQueries({ queryKey: [key] });
      }
      qc.invalidateQueries({ queryKey: ['issues'] });
      qc.invalidateQueries({ queryKey: ['analytics'] });
      qc.invalidateQueries({ queryKey: ['backlog'] });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['kpi'] });
      break;
    case 'backlog':
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['backlog'] });
      qc.invalidateQueries({ queryKey: ['planning'] });
      break;
    case 'planning':
      qc.invalidateQueries({ queryKey: ['projects'] });
      qc.invalidateQueries({ queryKey: ['projects-portfolio'] });
      qc.invalidateQueries({ queryKey: ['project-plan'] });
      qc.invalidateQueries({ queryKey: ['planning'] });
      qc.invalidateQueries({ queryKey: ['backlog'] });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['personal-settings'] });
      break;
    case 'worklogs':
      qc.invalidateQueries({ queryKey: ['backlog', 'project-quarters'] });
      qc.invalidateQueries({ queryKey: ['backlog', 'stages'] });
      qc.invalidateQueries({ queryKey: ['employees'] });
      qc.invalidateQueries({ queryKey: ['capacity'] });
      qc.invalidateQueries({ queryKey: ['analytics'] });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['dashboard-norm-work'] });
      qc.invalidateQueries({ queryKey: ['dashboard-categories'] });
      qc.invalidateQueries({ queryKey: ['kpi'] });
      break;
    case 'capacity':
      qc.invalidateQueries({ queryKey: ['capacity'] });
      qc.invalidateQueries({ queryKey: ['capacity-diff'] });
      qc.invalidateQueries({ queryKey: ['planning'] });
      qc.invalidateQueries({ queryKey: ['resource-plans'] });
      qc.invalidateQueries({ queryKey: ['gantt'] });
      qc.invalidateQueries({ queryKey: ['dashboard-norm-work'] });
      break;
    case 'analytics':
      qc.invalidateQueries({ queryKey: ['analytics'] });
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['dashboard-norm-work'] });
      qc.invalidateQueries({ queryKey: ['dashboard-categories'] });
      break;
    case 'employees':
      // Состав, активность и группы сотрудников: от них зависят ресурс
      // сценариев, секции групп, плашка «Без группы» и витрины.
      qc.invalidateQueries({ queryKey: ['employees'] });
      qc.invalidateQueries({ queryKey: ['employee', 'teams'] });
      qc.invalidateQueries({ queryKey: ['subgroup-shares'] });
      qc.invalidateQueries({ queryKey: ['teams'] });
      qc.invalidateQueries({ queryKey: ['capacity'] });
      qc.invalidateQueries({ queryKey: ['planning'] });
      qc.invalidateQueries({ queryKey: ['gantt'] });
      qc.invalidateQueries({ queryKey: ['resource-plans'] });
      qc.invalidateQueries({ queryKey: ['dashboard-norm-work'] });
      qc.invalidateQueries({ queryKey: ['dashboard', 'hours-balance'] });
      break;
    case 'hours_balance':
      qc.invalidateQueries({ queryKey: ['dashboard', 'hours-balance'] });
      break;
    case 'projects':
      for (const key of ['projects', 'project-detail', 'project-plan', 'projects-portfolio', 'dashboard-norm-work']) {
        qc.invalidateQueries({ queryKey: [key] });
      }
      qc.invalidateQueries({ queryKey: ['scope', 'projects'] });
      break;
    case 'resource_planning':
      qc.invalidateQueries({ queryKey: ['gantt'] });
      qc.invalidateQueries({ queryKey: ['resource-plans'] });
      qc.invalidateQueries({ queryKey: ['scheduled-blocks'] });
      // Только пометить устаревшими: пересчёт пересоздаёт строки фаз с новыми
      // id, и немедленный перезапрос открытой боковой панели ушёл бы по старому
      // id раньше обновления диаграммы — 404. Новый id сам запросит свежий список.
      qc.invalidateQueries({ queryKey: ['assignment-candidates'], refetchType: 'none' });
      qc.invalidateQueries({ queryKey: ['plan-quality'] });
      qc.invalidateQueries({ queryKey: ['plan-diff'] });
      break;
    default:
      break;
  }
}
