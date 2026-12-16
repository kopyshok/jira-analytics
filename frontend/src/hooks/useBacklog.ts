import { useQuery, useMutation, useMutationState, useQueryClient } from '@tanstack/react-query';
import {
  getBacklogItems,
  createBacklogItem,
  updateBacklogItem,
  deleteBacklogItem,
  linkJira,
  unlinkJira,
  refreshFromJiraStream,
  type BacklogRefreshProgress,
  type BacklogRefreshDone,
  archiveBacklogItem,
  restoreBacklogItem,
  setBacklogIncluded,
  setProjectIncluded,
  setProjectPriority,
  setProjectPerson,
  getMinorChangesSummary,
} from '../api/backlog';
import { getProjects } from '../api/projects';
import { choosePlanSource, type PlanChoiceBody } from '../api/issues';
import type { BacklogView } from '../types/api';

/** Сводка минорных изменений по командам шапки. */
export const useMinorChangesSummary = (teams?: string) =>
  useQuery({
    queryKey: ['backlog', 'minor-changes', teams],
    queryFn: () => getMinorChangesSummary(teams),
  });

export const useProjects = () =>
  useQuery({ queryKey: ['projects'], queryFn: getProjects });

export const useBacklogItems = (
  view: BacklogView,
  year: number,
  quarter: number,
  teams?: string,
  subgroups?: string,
) =>
  useQuery({
    queryKey: ['backlog', view, teams, subgroups, year, quarter],
    queryFn: () => getBacklogItems(view, year, quarter, undefined, teams, subgroups),
  });

function invalidateAllBacklog(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['backlog'] });
}

export const useCreateBacklogItem = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: createBacklogItem,
    onSuccess: () => invalidateAllBacklog(qc),
  });
};

export const useUpdateBacklogItem = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: Parameters<typeof updateBacklogItem>[1] }) =>
      updateBacklogItem(id, data),
    onSuccess: (_, {data}) => {
      invalidateAllBacklog(qc);
      if ('priority' in data || 'customer' in data || 'assignee_employee_id' in data || 'developer_employee_id' in data) {
        void qc.invalidateQueries({queryKey:['planning','allocations']});
        void qc.invalidateQueries({queryKey:['resource-plans']});
      }
      if ('priority' in data) {
        void qc.invalidateQueries({queryKey:['projects-portfolio']});
      }
    },
  });
};

export const useDeleteBacklogItem = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: deleteBacklogItem,
    onSuccess: () => {
      invalidateAllBacklog(qc);
      qc.invalidateQueries({ queryKey: ['planning', 'scenarios'] });
    },
  });
};

export const useLinkJira = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, jira_key }: { id: string; jira_key: string }) =>
      linkJira(id, jira_key),
    onSuccess: () => invalidateAllBacklog(qc),
  });
};

export const useUnlinkJira = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => unlinkJira(id),
    onSuccess: () => invalidateAllBacklog(qc),
  });
};

type RefreshInput = {
  onProgress?: (e: BacklogRefreshProgress) => void;
  signal?: AbortSignal;
  /** Обновить только эти задачи; пусто — весь список. */
  keys?: string[];
};
export const useRefreshFromJira = () => {
  const qc = useQueryClient();
  return useMutation<BacklogRefreshDone, Error, RefreshInput | void>({
    mutationFn: (input) =>
      refreshFromJiraStream(
        input?.onProgress ?? (() => {}), input?.signal, input?.keys,
      ),
    onSuccess: () => {
      invalidateAllBacklog(qc);
      qc.invalidateQueries({ queryKey: ['planning', 'scenarios'] });
    },
  });
};

export const useArchiveBacklogItem = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: archiveBacklogItem,
    onSuccess: () => invalidateAllBacklog(qc),
  });
};

export const useRestoreBacklogItem = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: restoreBacklogItem,
    onSuccess: () => invalidateAllBacklog(qc),
  });
};

const SET_INCLUDED_KEY = ['backlog', 'set-included'];

export const useSetProjectPerson = (onError: (e: Error) => void) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: setProjectPerson,
    onError,
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['backlog'] }),
      qc.invalidateQueries({ queryKey: ['planning', 'allocations'] }),
      qc.invalidateQueries({ queryKey: ['resource-plans'] }),
      qc.invalidateQueries({ queryKey: ['gantt'] }),
    ]),
  });
};

export const useSetProjectPriority = (onError: (e: Error) => void) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: setProjectPriority,
    onError,
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['backlog'] }),
      qc.invalidateQueries({ queryKey: ['planning', 'allocations'] }),
      qc.invalidateQueries({ queryKey: ['resource-plans'] }),
      qc.invalidateQueries({ queryKey: ['projects-portfolio'] }),
      qc.invalidateQueries({ queryKey: ['gantt'] }),
    ]),
  });
};

export const useSetProjectIncluded = (onError?: (e: Error) => void) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: setProjectIncluded,
    onError,
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['backlog'] }),
      qc.invalidateQueries({ queryKey: ['planning'] }),
      qc.invalidateQueries({ queryKey: ['resource-plans'] }),
    ]),
  });
};

/** Галочка «В план»: выключенная задача не попадает в сценарии.
 *  `onError` — на весь хук: колбэк из `mutate` при нескольких строках
 *  в полёте срабатывает только у последней. */
export const useSetBacklogIncluded = (onError?: (e: Error) => void) => {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: SET_INCLUDED_KEY,
    onError,
    mutationFn: ({ id, included }: { id: string; included: boolean }) =>
      setBacklogIncluded(id, included),
    // Ждём свежий список: иначе переключатель на миг отскакивает к старому значению.
    // После отказа тоже: сервер мог заблокировать включение, пока список был открыт.
    onSettled: () => Promise.all([
      qc.invalidateQueries({ queryKey: ['backlog'] }),
      qc.invalidateQueries({ queryKey: ['planning'] }),
    ]),
  });
};

/** Выбор значения по спорной оценке. Ждём свежий список: иначе спорная
 *  ячейка ещё мгновение висит после «Принять». */
export const useChoosePlanSource = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ issueId, body }: { issueId: string; body: PlanChoiceBody }) =>
      choosePlanSource(issueId, body),
    onSuccess: (_d, { issueId }) => {
      qc.invalidateQueries({ queryKey: ['planning'] });
      qc.invalidateQueries({ queryKey: ['hours-breakdown'] });
      qc.invalidateQueries({ queryKey: ['plan-history', issueId] });
      qc.invalidateQueries({ queryKey: ['plan-conflicts', issueId] });
      return qc.invalidateQueries({ queryKey: ['backlog'] });
    },
  });
};

/** Задачи, чья галочка «В план» сейчас сохраняется. */
export const useBacklogIncludedPending = (): Set<string> => {
  const ids = useMutationState({
    filters: { mutationKey: SET_INCLUDED_KEY, status: 'pending' },
    select: (m) => (m.state.variables as { id: string } | undefined)?.id,
  });
  return new Set(ids.filter((id): id is string => !!id));
};
