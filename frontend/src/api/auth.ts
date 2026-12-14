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

/** Показывать ли кнопку входа через корпоративный аккаунт. */
export function getSsoConfig(): Promise<{ enabled: boolean }> {
  return api.get<{ enabled: boolean }>('/auth/sso/config');
}

/** Переход на страницу входа Keycloak — обычной навигацией, не запросом. */
export const SSO_LOGIN_URL = `${BASE_URL}/auth/sso/login`;

/** То же, но Keycloak спросит логин и пароль: войти под другой учётной записью. */
export const SSO_OTHER_ACCOUNT_URL = `${SSO_LOGIN_URL}?other=true`;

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
