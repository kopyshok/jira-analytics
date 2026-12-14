import { api, BASE_URL } from './client';

export interface UserProfile {
  id: string;
  email: string;
  display_name: string;
  role: 'admin' | 'super_manager' | 'manager' | 'no_access';
  default_team: string | null;
  selected_teams: string[];
  selected_subgroups: string[];
  selected_theme: string;
  is_active: boolean;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
}

export function login(email: string, password: string): Promise<TokenResponse> {
  return api.post<TokenResponse>('/auth/login', { email, password });
}

export function logout(): Promise<void> {
  return api.post<void>('/auth/logout');
}

export interface AdminContact {
  display_name: string;
  email: string;
}

/** Показывать ли кнопку корпоративного входа (enabled) и форму с паролем (password_login). */
export interface SsoConfig {
  enabled: boolean;
  password_login: boolean;
}

export function getSsoConfig(): Promise<SsoConfig> {
  return api.get<SsoConfig>('/auth/sso/config');
}

/** Переход на страницу входа Keycloak — обычной навигацией, не запросом. */
export const SSO_LOGIN_URL = `${BASE_URL}/auth/sso/login`;

/** Администраторы — к ним обращается пользователь без доступа. */
export function listAdmins(): Promise<AdminContact[]> {
  return api.get<AdminContact[]>('/auth/admins');
}

export function getMe(): Promise<UserProfile> {
  return api.get<UserProfile>('/auth/me');
}

export function updateMyTeams(teams: string[], subgroups: string[] = []): Promise<UserProfile> {
  return api.put<UserProfile>('/auth/me/teams', { teams, subgroups });
}
