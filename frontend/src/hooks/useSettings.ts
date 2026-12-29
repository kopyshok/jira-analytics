import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  getJiraSettings, saveJiraSettings, testJiraCredentials, saveGenericSetting, getGenericSetting,
  getConfluenceSettings, saveConfluenceSettings, testConfluenceConnection,
  getTokenRenewal, getSsoSettings, saveSsoSettings, testSsoSettings,
} from '../api/settings';
import { getFinanceFields, getJiraBaseUrl, getJiraMigrationState, getQuarterResultsSwitch } from '../api/uiConfig';
import { jiraBrowseUrl } from '../utils/jiraLinks';

export function useJiraSettings() {
  return useQuery({
    queryKey: ['settings', 'jira'],
    queryFn: getJiraSettings,
  });
}

/** Базовый URL Jira для deep-link'ов — доступен всем залогиненным (не только админу). */
export function useJiraBaseUrl() {
  return useQuery({
    queryKey: ['ui-config', 'jira-base-url'],
    queryFn: getJiraBaseUrl,
    staleTime: 5 * 60_000,
  });
}

/** Финансовые колонки сценария — поля, включённые в настройках. Доступно всем вошедшим. */
export function useFinanceFields() {
  return useQuery({
    queryKey: ['ui-config', 'finance-fields'],
    queryFn: getFinanceFields,
    staleTime: 5 * 60_000,
  });
}

/** Показ результатов квартала. Пока ответа нет — выключен: экраны их не запрашивают. */
export function useQuarterResultsEnabled(): boolean {
  return useQuery({
    queryKey: ['ui-config', 'quarter-results'],
    queryFn: getQuarterResultsSwitch,
    staleTime: 5 * 60_000,
  }).data?.enabled ?? false;
}

/** Функция «ключ задачи → ссылка в Jira» по адресу из настроек. */
export function useJiraBrowseUrl(): (issueKey: string | null | undefined) => string | null {
  const baseUrl = useJiraBaseUrl().data?.base_url;
  return (issueKey) => jiraBrowseUrl(baseUrl, issueKey);
}

export function useSaveJiraSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: saveJiraSettings,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'jira'] });
      qc.invalidateQueries({ queryKey: ['settings', 'token-renewal'] });
    },
  });
}

export function useTestJiraCredentials() {
  return useMutation({ mutationFn: testJiraCredentials });
}

export function useSaveGenericSetting() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ key, value }: { key: string; value: string }) => saveGenericSetting(key, value),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['settings', 'generic', vars.key] });
      if (vars.key.startsWith('jira_finance_')) qc.invalidateQueries({ queryKey: ['ui-config', 'finance-fields'] });
    },
  });
}

/** Общие настройки читает только админ: на странице для остальных передайте enabled=false. */
export function useGenericSetting(key: string, enabled = true) {
  return useQuery({
    queryKey: ['settings', 'generic', key],
    queryFn: () => getGenericSetting(key),
    enabled,
  });
}

/** Состояние переезда на новую Jira: пока он не завершён, синхронизация остановлена. */
export function useJiraMigrationState() {
  return useQuery({
    queryKey: ['ui-config', 'jira-migration-state'],
    queryFn: getJiraMigrationState,
    staleTime: 60_000,
  });
}

/** Синхронизация с Jira остановлена до завершения переезда. */
export function useSyncBlocked(): boolean {
  return useJiraMigrationState().data?.sync_blocked ?? false;
}

export function useConfluenceSettings() {
  return useQuery({
    queryKey: ['settings', 'confluence'],
    queryFn: getConfluenceSettings,
  });
}

export function useSaveConfluenceSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: saveConfluenceSettings,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['settings', 'confluence'] });
      qc.invalidateQueries({ queryKey: ['settings', 'token-renewal'] });
    },
  });
}

export function useTestConfluenceConnection() {
  return useMutation({ mutationFn: testConfluenceConnection });
}

/** Самопродление ключей Jira и Confluence — только администратору (раздел настроек под админом). */
export function useTokenRenewal(enabled = true) {
  return useQuery({
    queryKey: ['settings', 'token-renewal'],
    queryFn: getTokenRenewal,
    enabled,
    staleTime: 5 * 60_000,
    refetchInterval: 30 * 60_000,
  });
}

/** Корпоративный вход (Keycloak) — только администратору. */
export function useSsoSettings() {
  return useQuery({ queryKey: ['settings', 'sso'], queryFn: getSsoSettings });
}

export function useSaveSsoSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: saveSsoSettings,
    onSuccess: (data) => qc.setQueryData(['settings', 'sso'], data),
  });
}

export function useTestSsoSettings() {
  return useMutation({ mutationFn: testSsoSettings });
}
