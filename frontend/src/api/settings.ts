import { api } from './client';
import type {
  ConfluenceSettingsResponse, ConfluenceTestResponse, JiraSettingsResponse, JiraTestResponse,
  TokenRenewalStatus,
} from '../types/api';

export const getJiraSettings = () =>
  api.get<JiraSettingsResponse>('/settings/jira');

export const saveJiraSettings = (body: { api_token?: string; base_url?: string; token_expires_at?: string | null }) =>
  api.put<JiraSettingsResponse>('/settings/jira', body);

export const testJiraCredentials = (body: { api_token: string; base_url: string }) =>
  api.post<JiraTestResponse>('/settings/jira/test', body);

export const saveGenericSetting = (key: string, value: string) =>
  api.put<{ key: string; ok: boolean }>('/settings/generic', { key, value });

export const getGenericSetting = (key: string) =>
  api.get<{ key: string; value: string | null }>(`/settings/generic/${key}`);

export const getTokenRenewal = () =>
  api.get<TokenRenewalStatus>('/settings/token-renewal');

export const getConfluenceSettings = () =>
  api.get<ConfluenceSettingsResponse>('/settings/confluence');

export const saveConfluenceSettings = (body: { api_token?: string; base_url?: string; token_expires_at?: string | null }) =>
  api.put<ConfluenceSettingsResponse>('/settings/confluence', body);

export const testConfluenceConnection = () =>
  api.post<ConfluenceTestResponse>('/settings/confluence/test');

export interface SsoSettings {
  enabled: boolean;
  password_login_off: boolean;
  issuer: string | null;
  client_id: string | null;
  has_secret: boolean;
  redirect_uri: string | null;
}

export interface SsoSettingsUpdate {
  enabled?: boolean;
  password_login_off?: boolean;
  issuer?: string;
  client_id?: string;
  client_secret?: string;
  redirect_uri?: string;
}

export const getSsoSettings = () => api.get<SsoSettings>('/settings/sso');

export const saveSsoSettings = (body: SsoSettingsUpdate) =>
  api.put<SsoSettings>('/settings/sso', body);

export const testSsoSettings = () =>
  api.post<{ connected: boolean; error: string | null }>('/settings/sso/test');
