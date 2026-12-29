import { api } from './client';

export interface HiddenSectionsResponse {
  keys: string[];
}

export const getHiddenSections = (): Promise<HiddenSectionsResponse> =>
  api.get<HiddenSectionsResponse>('/ui-config/hidden-sections');

export const putHiddenSections = (keys: string[]): Promise<HiddenSectionsResponse> =>
  api.put<HiddenSectionsResponse>('/ui-config/hidden-sections', { keys });

export interface JiraBaseUrlResponse {
  base_url: string | null;
}

export const getJiraBaseUrl = (): Promise<JiraBaseUrlResponse> =>
  api.get<JiraBaseUrlResponse>('/ui-config/jira-base-url');

/** Финансовое поле проекта, для которого в настройках выбрано поле Jira. */
export interface FinanceFieldInfo {
  key: string;
  label: string;
  summable: boolean;
}

export const getFinanceFields = (): Promise<FinanceFieldInfo[]> =>
  api.get<FinanceFieldInfo[]>('/ui-config/finance-fields');

/** Показ результатов квартала: включает администратор в «Настройки → Планирование». */
export const getQuarterResultsSwitch = (): Promise<{ enabled: boolean }> =>
  api.get<{ enabled: boolean }>('/ui-config/quarter-results');

export interface JiraMigrationStateResponse {
  state: 'pending' | 'done';
  sync_blocked: boolean;
}

export const getJiraMigrationState = (): Promise<JiraMigrationStateResponse> =>
  api.get<JiraMigrationStateResponse>('/ui-config/jira-migration-state');
