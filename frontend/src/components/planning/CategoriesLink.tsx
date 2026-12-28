import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { Tags } from 'lucide-react';
import { getHiddenSections } from '../../api/uiConfig';

/**
 * Значок у ключа задачи в строке сценария: открывает «Разбор задач» на этой
 * задаче — там срабатывает поиск по ключу. Раздел скрыт в настройках
 * видимости — значка нет, как и пункта меню.
 */
export default function CategoriesLink({ issueKey }: { issueKey: string }) {
  // Тот же запрос и кэш, что у меню (navConfig).
  const { data: hidden } = useQuery({
    queryKey: ['ui-config', 'hidden-sections'],
    queryFn: getHiddenSections,
    staleTime: 60_000,
  });
  if (hidden?.keys.includes('/categories')) return null;
  return (
    <Link
      to={'/categories?q=' + encodeURIComponent(issueKey)}
      title="Открыть в разборе задач (раздел «Категории задач»)"
      aria-label={`Открыть ${issueKey} в разборе задач`}
      onClick={(e) => e.stopPropagation()}
      style={{ display: 'inline-flex', verticalAlign: 'middle', color: 'var(--accent-text, #b9a2ff)' }}
    >
      <Tags size={13} />
    </Link>
  );
}
