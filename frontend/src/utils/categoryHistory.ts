export const archived = new Set(['archive', 'archive_target']);
export function rememberChoice(key: string, code: string | null) {
  if (!code || archived.has(code)) return;
  try {
    const counts = JSON.parse(localStorage.getItem(key) || '{}');
    counts[code] = (counts[code] || 0) + 1;
    localStorage.setItem(key, JSON.stringify(counts));
  } catch { /* Сохранение категории не зависит от доступности локальной истории. */ }
}
