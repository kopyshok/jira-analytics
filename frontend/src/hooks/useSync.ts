import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  reloadWorklogsStream, type WorklogReloadProgress, type WorklogReloadDone,
  updateWorklogsStream, type WorklogUpdateProgress, type WorklogUpdateDone,
  reloadIssuesStream, type IssuesReloadProgress, type IssuesReloadDone,
  getSyncStatus, getJiraProjects, getJiraFields, getJiraTeams,
  getTeams, getJiraIssueTypes, getReloadDates,
} from '../api/sync';
import { batchScopeProjects } from '../api/scope';
import { recalculateAll } from '../api/mapping';
import type { WorklogReloadRequest, IssuesReloadRequest } from '../types/api';

export const useSyncStatus = () =>
  useQuery({ queryKey: ['sync', 'status'], queryFn: getSyncStatus });

// Даты запоминает сервер после успешного прогона — после него перечитываем.
const RELOAD_DATES_KEY = ['sync', 'reload-dates'];
export const useReloadDates = () =>
  useQuery({ queryKey: RELOAD_DATES_KEY, queryFn: getReloadDates });

type ReloadInput = {
  req: WorklogReloadRequest;
  onProgress?: (e: WorklogReloadProgress) => void;
  signal?: AbortSignal;
};
export const useReloadWorklogs = () => {
  const qc = useQueryClient();
  return useMutation<WorklogReloadDone, Error, ReloadInput>({
    mutationFn: ({ req, onProgress, signal }) =>
      reloadWorklogsStream(req, onProgress ?? (() => {}), signal),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['employees'] });
      qc.invalidateQueries({ queryKey: ['capacity'] });
      qc.invalidateQueries({ queryKey: RELOAD_DATES_KEY });
    },
  });
};

type UpdateInput = {
  req: { since: string; teams?: string[] };
  onProgress?: (e: WorklogUpdateProgress) => void;
  signal?: AbortSignal;
};
export const useUpdateWorklogs = () => {
  const qc = useQueryClient();
  return useMutation<WorklogUpdateDone, Error, UpdateInput>({
    mutationFn: ({ req, onProgress, signal }) =>
      updateWorklogsStream(req, onProgress ?? (() => {}), signal),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['employees'] });
      qc.invalidateQueries({ queryKey: ['capacity'] });
      qc.invalidateQueries({ queryKey: ['issues', 'tree'] });
      qc.invalidateQueries({ queryKey: RELOAD_DATES_KEY });
    },
  });
};

type IssuesReloadInput = {
  req: IssuesReloadRequest;
  onProgress?: (e: IssuesReloadProgress) => void;
  signal?: AbortSignal;
};
export const useReloadIssues = () => {
  const qc = useQueryClient();
  return useMutation<IssuesReloadDone, Error, IssuesReloadInput>({
    mutationFn: ({ req, onProgress, signal }) =>
      reloadIssuesStream(req, onProgress ?? (() => {}), signal),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['issues', 'tree'] });
      qc.invalidateQueries({ queryKey: ['sync', 'status'] });
      qc.invalidateQueries({ queryKey: ['analytics'] });
      qc.invalidateQueries({ queryKey: RELOAD_DATES_KEY });
    },
  });
};

export const useRecalculateMapping = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: recalculateAll,
    onSuccess: () => qc.invalidateQueries({ queryKey: ['analytics'] }),
  });
};

// Browse Jira
export const useJiraProjects = (search?: string, team?: string) =>
  useQuery({
    queryKey: ['jira', 'projects', search, team],
    queryFn: () => getJiraProjects(search, team),
    enabled: false,  // manual trigger
    retry: false,
  });

export const useJiraFields = () =>
  useQuery({
    queryKey: ['jira', 'fields'],
    queryFn: getJiraFields,
    enabled: false,
    retry: false,
  });

export const useJiraTeams = () =>
  useQuery({
    queryKey: ['jira', 'teams'],
    queryFn: getJiraTeams,
    enabled: false,
    retry: false,
    staleTime: 60_000,
  });

// Distinct список команд из локальной БД — мгновенный, без Jira API.
// Используется глобальным фильтром команд в шапке.
export const useTeams = () =>
  useQuery({
    queryKey: ['teams'],
    queryFn: getTeams,
    staleTime: 60_000,
  });

export const useJiraIssueTypes = () =>
  useQuery({
    queryKey: ['jira', 'issuetypes'],
    queryFn: getJiraIssueTypes,
    retry: false,
    staleTime: 300_000,
  });

// Batch scope
export const useBatchScopeProjects = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: batchScopeProjects,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['scope', 'projects'] });
    },
  });
};
