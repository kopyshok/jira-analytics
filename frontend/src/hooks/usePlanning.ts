import { useQueries, useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { App } from 'antd';
import { api } from '../api/client';
import {
  getScenarios,
  getScenario,
  createScenario,
  updateScenario,
  deleteScenario,
  approveScenario,
  revertScenario,
  syncScenarioBacklog,
  getScenarioAllocations,
  patchAllocation,
  patchAllocationPerson,
  getScenarioAssigneeCandidates,
  reorderAllocations,
  getScenarioResource,
  getScenarioRules,
  putScenarioRules,
  fetchCapacityDiff,
  acknowledgeDrift,
  fetchScenarioRevisions,
  fetchRevisionDiff,
  patchAllocationOverride,
  type AllocationOverridePayload,
} from '../api/planning';
import { updateBacklogItem } from '../api/backlog';
import { setIssueSubgroup } from '../api/issues';
import type { AllocationResponse, BacklogItemResponse, QuarterResult, ScenarioResponse, ScenarioRuleOut, ScenarioRuleInput, ResourceSummaryOut } from '../types/api';
import type { AssignmentCandidateGroup } from '../api/resourcePlanning';

export const useScenarios = (year?: string, quarter?: string, status?: 'draft' | 'approved', teams?: string) =>
  useQuery({
    queryKey: ['planning', 'scenarios', year, quarter, status, teams],
    queryFn: () => getScenarios(year, quarter, status, teams),
  });

export const useScenario = (id: string | null) =>
  useQuery({
    queryKey: ['planning', 'scenario', id],
    queryFn: () => getScenario(id!),
    enabled: !!id,
  });

export const useCreateScenario = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: createScenario,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['planning'] }),
  });
};

export const useUpdateScenario = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      data,
    }: {
      id: string;
      data: { name?: string; team?: string | null; external_qa_hours?: number | null };
    }) => updateScenario(id, data),
    // Новое имя — сразу в кэш сценария и списков, иначе шапка и выпадающий
    // список до перезапроса мигают старым именем.
    onMutate: ({ id, data }) => {
      const name = data.name;
      if (name === undefined) return;
      qc.setQueryData<ScenarioResponse>(['planning', 'scenario', id], (old) =>
        old ? { ...old, name } : old,
      );
      qc.setQueriesData<ScenarioResponse[]>({ queryKey: ['planning', 'scenarios'] }, (old) =>
        old?.map((s) => (s.id === id ? { ...s, name } : s)),
      );
    },
    onError: (_err, vars) => {
      qc.invalidateQueries({ queryKey: ['planning', 'scenario', vars.id] });
      qc.invalidateQueries({ queryKey: ['planning', 'scenarios'] });
    },
    onSuccess: (res, vars) => {
      qc.setQueryData(['planning', 'scenario', vars.id], res);
      qc.invalidateQueries({ queryKey: ['planning', 'scenario', vars.id] });
      qc.invalidateQueries({ queryKey: ['planning', 'scenario', vars.id, 'resource'] });
      qc.invalidateQueries({ queryKey: ['planning', 'scenarios'] });
    },
  });
};

export const useDeleteScenario = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: deleteScenario,
    // onMutate (ДО запроса): отменяем in-flight запросы по сценарию и убираем
    // его из кэша списков. Без этого useScenario / useScenarioAllocations
    // успевают отловить 404 при refetch'е после invalidate.
    onMutate: async (id) => {
      await qc.cancelQueries({ queryKey: ['planning', 'scenario', id] });
      await qc.cancelQueries({ queryKey: ['planning', 'allocations', id] });
      const lists = qc.getQueriesData<ScenarioResponse[]>({ queryKey: ['planning', 'scenarios'] });
      qc.setQueriesData<ScenarioResponse[]>(
        { queryKey: ['planning', 'scenarios'] },
        (old) => (old ? old.filter((s) => s.id !== id) : old),
      );
      qc.removeQueries({ queryKey: ['planning', 'scenario', id] });
      qc.removeQueries({ queryKey: ['planning', 'allocations', id] });
      return { lists };
    },
    // Сервер не удалил — сценарий возвращается в списки, затем сверяемся с сервером.
    onError: (_e, _id, ctx) => {
      ctx?.lists.forEach(([key, data]) => qc.setQueryData(key, data));
      qc.invalidateQueries({ queryKey: ['planning', 'scenarios'] });
    },
    // onSuccess инвалидируем только список (не wildcard-planning), чтобы
    // не ресетать удалённый сценарий обратно через observer re-fetch.
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: ['planning', 'scenarios'] }),
  });
};

function quarterResultsQuery(id: string | null, team: string | null | undefined, draft: boolean) {
  return {
    queryKey: ['planning', 'results', id, team, draft],
    enabled: !!id && !!team,
    queryFn: () => api.get<Record<string, QuarterResult>>(`/planning/scenarios/${id}/results`),
  };
}

export function useQuarterResults(id: string | null, team: string | null | undefined, draft: boolean) {
  return useQuery(quarterResultsQuery(id, team, draft));
}

export function useApprovedDeliveries(team: string, quarterly?: BacklogItemResponse[]) {
  // В бэклоге может быть выбран другой черновик. Связи относятся к утверждению за период.
  const scenarios = team && quarterly
    ? [...new Set(quarterly.flatMap(item => item.approved_scenarios?.map(s => s.id) ?? []))]
    : [];
  const queries = useQueries({ queries: scenarios.map(id => quarterResultsQuery(id, team, false)) });
  const byProject = new Map<string, { scenarioId: string; allocId: string; row: QuarterResult }>();
  queries.forEach(({ data }, i) => {
    for (const [allocId, row] of Object.entries(data ?? {})) {
      if (row.team === team && row.mode === 'deliver') {
        byProject.set(row.key, { scenarioId: scenarios[i], allocId, row });
      }
    }
  });
  return byProject;
}

export const useApproveScenario = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: approveScenario,
    onError: () => qc.invalidateQueries({ queryKey: ['planning'] }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['planning'] });
      qc.invalidateQueries({ queryKey: ['capacity-diff'] });
    },
  });
};

export const useRevertScenario = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: revertScenario,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      qc.invalidateQueries({ queryKey: ['planning'] });
      qc.removeQueries({ queryKey: ['capacity-diff'] });
    },
  });
};

export const useSyncScenarioBacklog = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: syncScenarioBacklog,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['planning'] }),
  });
};

export const useScenarioAllocations = (scenarioId: string | null) =>
  useQuery({
    queryKey: ['planning', 'allocations', scenarioId],
    queryFn: () => getScenarioAllocations(scenarioId!),
    enabled: !!scenarioId,
  });

export const usePatchAllocation = () => {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  // NOTE: TanStack cancelQueries cancels running *queries*, not in-flight mutations.
  // Rapid-fire clicks may cause out-of-order server responses; acceptable for a
  // single-user app. The optimistic cache is always overwritten by onSettled invalidation.
  return useMutation<
    AllocationResponse,
    Error,
    {
      scenarioId: string;
      allocId: string;
      data: { included?: boolean; planned_hours?: number; lift?: boolean };
    },
    { prev?: AllocationResponse[] }
  >({
    mutationFn: ({ scenarioId, allocId, data }) => patchAllocation(scenarioId, allocId, data),
    onMutate: async ({ scenarioId, allocId, data }) => {
      const key = ['planning', 'allocations', scenarioId];
      await qc.cancelQueries({ queryKey: key });
      const prev = qc.getQueryData<AllocationResponse[]>(key);
      if (prev && data.included !== undefined) {
        const updated = prev.map((a) =>
          a.id === allocId ? { ...a, included: data.included! } : a,
        );
        // При включении (False → True) поднимаем строку в начало списка — backend
        // делает то же через sort_order = min−1, но optimistic update должен
        // отразить это мгновенно, иначе строка остаётся на месте до refetch'а.
        // Тумблер «Поднимать наверх» выключен (lift=false) — сервер порядок не
        // меняет, и локальный подъём дал бы двойной прыжок: вверх и обратно.
        const wasIncluded = prev.find((a) => a.id === allocId)?.included ?? false;
        if (data.included === true && !wasIncluded && data.lift !== false) {
          const idx = updated.findIndex((a) => a.id === allocId);
          if (idx > 0) {
            const [row] = updated.splice(idx, 1);
            updated.unshift(row);
          }
        }
        qc.setQueryData<AllocationResponse[]>(key, updated);
      }
      return { prev };
    },
    onError: (_err, vars, ctx) => {
      if (ctx?.prev) {
        qc.setQueryData(['planning', 'allocations', vars.scenarioId], ctx.prev);
      }
      notification.error({ title: 'Не удалось сохранить изменение' });
    },
    onSettled: (_data, _err, vars) => {
      // Синхронизируем кэш с сервером, чтобы получить актуальный planned_hours.
      // НЕ инвалидируем resource — ёмкость команды не меняется при переключении идеи.
      qc.invalidateQueries({ queryKey: ['planning', 'allocations', vars.scenarioId] });
      qc.invalidateQueries({ queryKey: ['planning', 'results', vars.scenarioId] });
    },
  });
};

export const useScenarioResource = (sid?: string, enabled = true) =>
  useQuery({
    queryKey: ['planning', 'scenario', sid, 'resource'],
    queryFn: () => getScenarioResource(sid!),
    enabled: !!sid && enabled,
    staleTime: 60_000,
  });

export function useScenarioResourceSummary(
  scenarioId: string | undefined,
  enabled = true,
) {
  return useQuery({
    // Ключ под зонтиком ['planning', 'scenario', id, ...]: любая мутация,
    // инвалидирующая сценарий (useUpdateScenario, useSyncScenarioBacklog,
    // useApproveScenario и т.д.), автоматически обновит и эту сводку.
    // Раньше был отдельный корень ['scenario-resource-summary', id] —
    // изменение external_qa_hours через ExternalQaInput не обновляло верхнюю
    // таблицу, приходилось перезагружать страницу.
    queryKey: ['planning', 'scenario', scenarioId, 'summary'],
    queryFn: () =>
      api.get<ResourceSummaryOut>(`/planning/scenarios/${scenarioId}/resource-summary`),
    enabled: enabled && !!scenarioId,
    staleTime: 30_000,
  });
}

export function useCopyRulesFromScenario() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      scenarioId,
      sourceScenarioId,
    }: {
      scenarioId: string;
      sourceScenarioId: string;
    }) =>
      api.post<ScenarioRuleOut[]>(
        `/planning/scenarios/${scenarioId}/copy-rules-from-scenario?source_scenario_id=${sourceScenarioId}`,
        {},
      ),
    onSuccess: (_data, { scenarioId }) => {
      qc.invalidateQueries({ queryKey: ['planning', 'scenario', scenarioId] });
    },
  });
}

export const useScenarioRules = (sid?: string) =>
  useQuery({
    queryKey: ['planning', 'scenario', sid, 'rules'],
    queryFn: () => getScenarioRules(sid!),
    enabled: !!sid,
    staleTime: 60_000,
  });

export const usePutScenarioRules = () => {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  return useMutation<ScenarioRuleOut[], Error, { scenarioId: string; rules: ScenarioRuleInput[] }>({
    mutationFn: ({ scenarioId, rules }) => putScenarioRules(scenarioId, rules),
    onSuccess: (_d, vars) => {
      qc.invalidateQueries({ queryKey: ['planning', 'scenario', vars.scenarioId] });
      notification.success({ title: 'Правила сохранены' });
    },
    onError: (err) => {
      notification.error({ title: 'Не удалось сохранить правила', description: err.message });
    },
  });
};

export const useReorderAllocations = () => {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  return useMutation<
    AllocationResponse[],
    Error,
    { scenarioId: string; orderedIds: string[] },
    { prev?: AllocationResponse[] }
  >({
    mutationFn: ({ scenarioId, orderedIds }) => reorderAllocations(scenarioId, orderedIds),
    onMutate: async ({ scenarioId, orderedIds }) => {
      const key = ['planning', 'allocations', scenarioId];
      await qc.cancelQueries({ queryKey: key });
      const prev = qc.getQueryData<AllocationResponse[]>(key);
      if (prev) {
        const byId = new Map(prev.map((a) => [a.id, a]));
        const reordered: AllocationResponse[] = [];
        orderedIds.forEach((id) => {
          const a = byId.get(id);
          if (a) {
            reordered.push(a);
            byId.delete(id);
          }
        });
        // Не упомянутые — в конец, сохраняя относительный порядок.
        byId.forEach((a) => reordered.push(a));
        qc.setQueryData<AllocationResponse[]>(key, reordered);
      }
      return { prev };
    },
    onError: (_err, vars, ctx) => {
      if (ctx?.prev) {
        qc.setQueryData(['planning', 'allocations', vars.scenarioId], ctx.prev);
      }
      notification.error({ title: 'Не удалось изменить порядок' });
    },
    onSettled: (_data, _err, vars) => {
      qc.invalidateQueries({ queryKey: ['planning', 'allocations', vars.scenarioId] });
    },
  });
};

/** Группа идеи. Пишется на задачу — та же операция, что в стопке разбора. */
export const useSetAllocationSubgroup = () => {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  return useMutation<
    unknown,
    Error,
    { scenarioId: string; issueId: string; subgroupId: string | null }
  >({
    mutationFn: ({ issueId, subgroupId }) => setIssueSubgroup(issueId, subgroupId),
    onSuccess: (_res, vars) => {
      qc.invalidateQueries({ queryKey: ['planning', 'allocations', vars.scenarioId] });
      qc.invalidateQueries({ queryKey: ['backlog'] });
      qc.invalidateQueries({ queryKey: ['issues'] });
    },
    onError: () => {
      notification.error({ title: 'Не удалось сменить группу' });
    },
  });
};

export const usePatchAllocationPerson = () => {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  return useMutation({
    mutationFn: patchAllocationPerson,
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['planning', 'allocations'] }),
      qc.invalidateQueries({ queryKey: ['backlog'] }),
      qc.invalidateQueries({ queryKey: ['resource-plans'] }),
      qc.invalidateQueries({ queryKey: ['gantt'] }),
    ]),
    onError: (error) => notification.error({ title: 'Не удалось сохранить назначение', description: error.message }),
  });
};

/** Кандидаты строки сценария — грузятся, когда список открыт.
 *  phase='dev' — для колонки «Разработчик». */
export function useScenarioAssigneeCandidates(
  scenarioId: string,
  backlogItemId: string,
  enabled: boolean,
  phase: 'analyst' | 'dev' = 'analyst',
) {
  return useQuery<AssignmentCandidateGroup[]>({
    queryKey: ['planning', 'assignee-candidates', scenarioId, backlogItemId, phase],
    queryFn: () => getScenarioAssigneeCandidates(scenarioId, backlogItemId, phase),
    enabled: enabled && !!scenarioId && !!backlogItemId,
    staleTime: 30_000,
  });
}

export function useCapacityDiff(scenarioId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ['capacity-diff', scenarioId],
    queryFn: ({ signal }) => fetchCapacityDiff(scenarioId!, signal),
    enabled: enabled && !!scenarioId,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

export function useAcknowledgeDrift() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (scenarioId: string) => acknowledgeDrift(scenarioId),
    onSuccess: (_, scenarioId) => {
      // Suppress indicator locally without re-fetching
      qc.setQueryData(['capacity-diff', scenarioId], { has_changes: false, changed_employees: [] });
      qc.invalidateQueries({ queryKey: ['scenarios'] });
    },
  });
}

export function useScenarioRevisions(scenarioId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ['planning', 'scenario', scenarioId, 'revisions'],
    queryFn: () => fetchScenarioRevisions(scenarioId!),
    enabled: enabled && !!scenarioId,
  });
}

export function useRevisionDiff(scenarioId: string | undefined, r1: number | null, r2: number | null) {
  return useQuery({
    queryKey: ['planning', 'scenario', scenarioId, 'revisions', 'diff', r1, r2],
    queryFn: () => fetchRevisionDiff(scenarioId!, r1!, r2!),
    enabled: !!scenarioId && r1 != null && r2 != null && r1 !== r2,
  });
}

export function useAllocationOverrideMutation(scenarioId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      allocationId,
      payload,
    }: {
      allocationId: string;
      payload: AllocationOverridePayload;
    }) => patchAllocationOverride(scenarioId, allocationId, payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['planning', 'allocations', scenarioId] });
      qc.invalidateQueries({ queryKey: ['planning-continuation', scenarioId] });
    },
  });
}

export function usePatchBacklogPriority() {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  return useMutation({
    mutationFn: ({ backlogItemId, priority }: { backlogItemId: string; priority: number | null }) =>
      updateBacklogItem(backlogItemId, { priority }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['projects-portfolio'] });
      qc.invalidateQueries({ queryKey: ['backlog'] });
      qc.invalidateQueries({ queryKey: ['planning', 'scenarios'] });
      qc.invalidateQueries({ queryKey: ['planning', 'allocations'] });
    },
    onError: () => {
      notification.error({ title: 'Не удалось сохранить приоритет' });
    },
  });
}

