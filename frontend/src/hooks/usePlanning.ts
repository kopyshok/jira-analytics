import { useCallback, useMemo } from 'react';
import { useQueries, useQuery, useMutation, useMutationState, useQueryClient } from '@tanstack/react-query';
import { tabId } from '../api/events';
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
  patchAllocationPriority,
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

type Toggle = {
  scenarioId: string;
  allocId: string;
  data: { included: boolean; lift: boolean };
  legacyStages?: boolean;
};

function withToggle(rows: AllocationResponse[], change: Toggle, saved?: AllocationResponse) {
  const idx = rows.findIndex(a => a.id === change.allocId);
  if (idx === -1) return rows;
  const previous = rows[idx];
  const next = rows.slice();
  // Сводка по другим командам и состав дерева приходят только с полным списком.
  next[idx] = saved ? {
    ...saved, multi_team_progress: previous.multi_team_progress,
    has_children_in_backlog: previous.has_children_in_backlog, project_estimate: previous.project_estimate,
  } : { ...previous, included: change.data.included };
  if (idx > 0 && change.data.lift && next[idx].included && !previous.included) {
    next.unshift(...next.splice(idx, 1));
  }
  return next;
}

export function useScenarioAllocations(scenarioId: string | null) {
  const query = useQuery({
    queryKey: ['planning', 'allocations', scenarioId],
    queryFn: () => getScenarioAllocations(scenarioId!),
    enabled: !!scenarioId,
  });
  // Поверх подтверждённых данных показываем ещё не сохранённые клики.
  // Ошибка одной строки не откатывает следующие клики или правки коллег.
  const pending = useMutationState({
    filters: { mutationKey: ['scenario-toggle', scenarioId], status: 'pending' },
    select: mutation => mutation.state.variables as Toggle,
  });
  const data = useMemo(() => query.data && pending.reduce(
    (rows, change) => withToggle(rows, change), query.data,
  ), [query.data, pending]);
  return { ...query, data, isSaving: pending.length > 0 };
}

export function usePatchAllocation(scenarioId: string | null) {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  const mutationKey = ['scenario-toggle', scenarioId];
  return useMutation<AllocationResponse, Error, Toggle>({
    mutationKey,
    scope: { id: 'scenario-toggle:' + scenarioId },
    mutationFn: ({ scenarioId, allocId, data }) => patchAllocation(scenarioId, allocId, { ...data, tab_id: tabId }),
    onSuccess: (saved, change) => {
      const queryKey = ['planning', 'allocations', change.scenarioId];
      // В старом плане снимаются все этапы проекта. Также сверяемся, если
      // во время сохранения пришло обновление от другого пользователя.
      if (change.legacyStages || qc.isFetching({ queryKey })) {
        void qc.invalidateQueries({ queryKey });
      } else {
        qc.setQueryData<AllocationResponse[]>(queryKey, rows => rows && withToggle(rows, change, saved));
      }
      void qc.invalidateQueries({ queryKey: ['backlog', 'project-quarters'] });
      void qc.invalidateQueries({ queryKey: ['project-plan'] });
    },
    onError: (error, change) => {
      void qc.invalidateQueries({ queryKey: ['planning', 'allocations', change.scenarioId] });
      notification.error({ title: 'Не удалось сохранить изменение', description: error.message });
    },
    onSettled: (_data, _err, change) => {
      if (qc.isMutating({ mutationKey }) === 1) {
        void qc.invalidateQueries({ queryKey: ['planning', 'results', change.scenarioId] });
      }
    },
  });
}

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

/**
 * Приоритет из строки сценария. У проекта он общий для команды на квартал сценария —
 * тот же, что в «Целевых задачах»; в утверждённом плане меняется и зафиксированное значение.
 * У остальных строк это приоритет самой задачи.
 */
export function usePatchRowPriority(scenarioId: string | null) {
  const qc = useQueryClient();
  const { notification } = App.useApp();
  const { mutateAsync: patchTask } = usePatchBacklogPriority();
  const { mutateAsync: patchProject } = useMutation({
    mutationFn: patchAllocationPriority,
    onError: (e: Error) =>
      notification.error({ title: 'Не удалось сохранить приоритет', description: e.message || undefined }),
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['backlog'] }),
      qc.invalidateQueries({ queryKey: ['planning', 'allocations'] }),
      qc.invalidateQueries({ queryKey: ['resource-plans'] }),
      qc.invalidateQueries({ queryKey: ['projects-portfolio'] }),
      qc.invalidateQueries({ queryKey: ['gantt'] }),
    ]),
  });
  return useCallback(
    (alloc: AllocationResponse, priority: number | null, previous: number | null): Promise<unknown> =>
      alloc.project_priority && scenarioId
        ? patchProject({ scenarioId, allocId: alloc.id, priority, previous })
        : patchTask({ backlogItemId: alloc.backlog_item_id, priority }),
    [patchTask, patchProject, scenarioId],
  );
}

