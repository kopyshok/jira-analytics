// Вход администратором до проверок: сессия сохраняется в файл и подставляется каждому окну.
import { request, type FullConfig } from '@playwright/test';
import { E2E_EMAIL, E2E_PASSWORD } from './helpers';

export default async function globalSetup(config: FullConfig) {
  const backendUrl = String(config.metadata.backendUrl);
  const path = String(config.projects[0].use.storageState);
  const api = await request.newContext();
  const res = await api.post(`${backendUrl}/api/v1/auth/login`, {
    data: { email: E2E_EMAIL, password: E2E_PASSWORD },
  });
  if (!res.ok()) throw new Error(`Вход не удался: ${res.status()} ${await res.text()}`);
  // Окно «Что нового» закрыло бы экран.
  const unread = await (await api.get(`${backendUrl}/api/v1/release-notes/unread`)).json();
  for (const version of unread.unread_versions) {
    await api.post(`${backendUrl}/api/v1/release-notes/mark-seen`, { data: { version } });
  }
  await api.storageState({ path });
  await api.dispose();
}
