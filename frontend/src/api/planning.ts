import { api } from './client';
import type {
  AllocationResponse, ScenarioResponse, ResourceBase, ScenarioRuleOut, ScenarioRuleInput,
  CapacityDiffResponse, ScenarioRevision, RevisionDiffResponse,
} from '../types/api';
import type { AssignmentCandidateGroup } from './resourcePlanning';

export const getScenarios = (year?: string, quarter?: string, status?: 'draft' | 'approved', teams?: string) =>
  api.get<ScenarioResponse[]>('/planning/scenarios', { year, quarter, status, teams });

export const getScenario = (id: string) =>
  api.get<ScenarioResponse>(`/planning/scenarios/${id}`);

export const createScenario = (data: { name: string; year: number; quarter: number; team: string }) =>
  api.post<ScenarioResponse>('/planning/scenarios', data);

export const updateScenario = (
  id: string,
  data: { name?: string; team?: string | null; external_qa_hours?: number | null },
) => api.patch<ScenarioResponse>(`/planning/scenarios/${id}`, data);

export const deleteScenario = (id: string) => api.del(`/planning/scenarios/${id}`);

export const approveScenario = ({ id, versions }: { id: string; versions: Record<string, string | null> }) =>
  api.post<ScenarioResponse>(`/planning/scenarios/${id}/approve`, { result_versions: versions });

export const revertScenario = (id: string) =>
  api.post<ScenarioResponse>(`/planning/scenarios/${id}/revert-to-draft`);

export const syncScenarioBacklog = (id: string) =>
  api.post<AllocationResponse[]>(`/planning/scenarios/${id}/sync-backlog`);

export const getScenarioAllocations = (id: string) =>
  api.get<AllocationResponse[]>(`/planning/scenarios/${id}/allocations`);

export const patchAllocation = (
  scenarioId: string,
  allocId: string,
  data: { included?: boolean; planned_hours?: number; lift?: boolean; tab_id?: string },
) => api.patch<AllocationResponse>(
  `/planning/scenarios/${scenarioId}/allocations/${allocId}`, data,
);

export const getScenarioResource = (sid: string) =>
  api.get<ResourceBase>(`/planning/scenarios/${sid}/resource`);

export const getScenarioRules = (sid: string) =>
  api.get<ScenarioRuleOut[]>(`/planning/scenarios/${sid}/rules`);

export const putScenarioRules = (sid: string, rules: ScenarioRuleInput[]) =>
  api.put<ScenarioRuleOut[]>(`/planning/scenarios/${sid}/rules`, { rules });

export type PersonField = 'assignee_employee_id' | 'developer_employee_id' | 'customer';

export const patchAllocationPerson = ({ scenarioId, alloc, field, value }: {
  scenarioId: string; alloc: AllocationResponse; field: PersonField; value: string | null;
}) => {
  const path = { assignee_employee_id: 'assignee', developer_employee_id: 'developer', customer: 'customer' };
  return api.patch<AllocationResponse>(
    `/planning/scenarios/${scenarioId}/allocations/${alloc.id}/${path[field]}`,
    { [field]: value, previous: alloc[field] ?? null, people_source_key: alloc.people_source_key },
  );
};

/** Приоритет проекта из строки сценария. previous — значение, которое видел пользователь. */
export const patchAllocationPriority = ({ scenarioId, allocId, ...data }: {
  scenarioId: string; allocId: string; priority: number | null; previous: number | null;
}) => api.patch<{ priority: number | null }>(
  `/planning/scenarios/${scenarioId}/allocations/${allocId}/priority`, data);

/** Кандидаты строки сценария: «Из Jira» / «Моя команда» / «Другие команды».
 *  phase='dev' — для колонки «Разработчик» («Из Jira» — поле «Разработчик»). */
export const getScenarioAssigneeCandidates = (
  scenarioId: string,
  backlogItemId: string,
  phase: 'analyst' | 'dev' = 'analyst',
) =>
  api.get<AssignmentCandidateGroup[]>(
    `/planning/scenarios/${scenarioId}/assignee-candidates`,
    { backlog_item_id: backlogItemId, phase },
  );

export const reorderAllocations = (
  scenarioId: string,
  orderedIds: string[],
): Promise<AllocationResponse[]> =>
  api.patch<AllocationResponse[]>(
    `/planning/scenarios/${scenarioId}/allocations/reorder`,
    { ordered_ids: orderedIds },
  );

export function fetchCapacityDiff(
  scenarioId: string,
  signal?: AbortSignal,
): Promise<CapacityDiffResponse> {
  return api.get<CapacityDiffResponse>(
    `/planning/scenarios/${scenarioId}/capacity-diff`,
    {},
    signal,
  );
}

export function acknowledgeDrift(scenarioId: string): Promise<{ ok: boolean }> {
  return api.patch<{ ok: boolean }>(
    `/planning/scenarios/${scenarioId}/acknowledge-drift`,
    {},
  );
}

export const fetchScenarioRevisions = (id: string) =>
  api.get<ScenarioRevision[]>(`/planning/scenarios/${id}/revisions`);

export const fetchRevisionDiff = (id: string, r1: number, r2: number) =>
  api.get<RevisionDiffResponse>(`/planning/scenarios/${id}/revisions/diff`, { r1: String(r1), r2: String(r2) });

// === Override + continuation-info ===

export interface AllocationOverridePayload {
  analyst: number | null;
  dev: number | null;
  qa: number | null;
  opo: number | null;
}

export interface AllocationOverrideResponse {
  id: string;
  scenario_id: string;
  backlog_item_id: string;
  override_estimate_analyst_hours: number | null;
  override_estimate_dev_hours: number | null;
  override_estimate_qa_hours: number | null;
  override_estimate_opo_hours: number | null;
}

export interface ContinuationInfoRow {
  spent: { analyst: number; dev: number; qa: number; opo: number };
  spent_total: number;
  is_continuation: boolean;
  jira_estimate: { analyst: number; dev: number; qa: number; opo: number };
}

export interface ContinuationInfoResponse {
  info_by_allocation_id: Record<string, ContinuationInfoRow>;
}

export const patchAllocationOverride = (
  scenarioId: string,
  allocationId: string,
  payload: AllocationOverridePayload,
): Promise<AllocationOverrideResponse> =>
  api.patch<AllocationOverrideResponse>(
    `/planning/scenarios/${scenarioId}/allocations/${allocationId}/override`,
    payload,
  );

export const getContinuationInfo = (scenarioId: string): Promise<ContinuationInfoResponse> =>
  api.get<ContinuationInfoResponse>(
    `/planning/scenarios/${scenarioId}/continuation-info`,
  );
