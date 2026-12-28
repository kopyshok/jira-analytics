import { useCallback, useMemo, useState } from 'react';
import type { AllocationResponse } from '../types/api';
import {
  nextSort, orderByIds, sortRows, type RowSort, type SortColumn, type SortContext, type SortRow,
} from '../utils/allocationSort';

const STORAGE_KEY = 'planning.sort';

function readStored(): RowSort | null {
  try {
    const v = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null');
    return v && typeof v.key === 'string' && (v.dir === 'asc' || v.dir === 'desc') ? { key: v.key, dir: v.dir } : null;
  } catch {
    return null;
  }
}

const idsOf = (rows: SortRow[]) => rows.flatMap(row => row.items.map(a => a.id));

/**
 * Сортировка списка сценария по колонке. Выбор запоминается в браузере.
 * Порядок считается в момент щелчка (и при смене `scope` — сценария, отбора, догрузки данных)
 * и дальше не меняется: правка значения строку не двигает, пока не нажать «пересортировать».
 * `scope === null` — данные ещё не загружены.
 */
export function useScenarioSort<S extends { items: AllocationResponse[]; rows: R[] }, R extends SortRow = S['rows'][number]>(
  sections: S[], columns: readonly SortColumn[], ctx: SortContext, scope: string | null,
) {
  const [stored, setStored] = useState<RowSort | null>(readStored);
  const [tick, setTick] = useState(0);
  const column = stored ? columns.find(c => c.key === stored.key) : undefined;
  // Колонку скрыли (финансы, ОПЭ, группы) — сортировки нет, пока она не вернётся.
  const sort = column ? stored : null;

  const save = useCallback((next: RowSort | null) => {
    setStored(next);
    try {
      if (next) localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      else localStorage.removeItem(STORAGE_KEY);
    } catch {
      // приватный режим браузера — просто не запоминаем
    }
  }, []);
  const toggleSort = useCallback((key: string) => save(nextSort(sort, key)), [save, sort]);
  const resetSort = useCallback(() => save(null), [save]);
  const resort = useCallback(() => setTick(t => t + 1), []);

  // Как стояли бы строки, если бы порядок пересчитывался при каждой правке.
  const liveIds = useMemo(
    () => (sort ? sections.flatMap(sec => idsOf(sortRows(sec.rows, sort, ctx))) : []),
    [sections, sort, ctx],
  );
  const signature = sort && scope !== null ? `${scope}|${sort.key}|${sort.dir}|${tick}` : null;
  const [held, setHeld] = useState<{ signature: string | null; ids: string[] }>({ signature: null, ids: [] });
  let ids = held.ids;
  if (held.signature !== signature) {
    ids = liveIds;
    setHeld({ signature, ids });
  }

  const sorted = useMemo<S[]>(
    () => (sort
      ? sections.map((sec) => {
          const rows = orderByIds(sec.rows, ids);
          return { ...sec, rows, items: rows.flatMap(row => row.items) };
        })
      : sections),
    [sections, sort, ids],
  );
  const sortStale = !!sort && sorted.flatMap(sec => idsOf(sec.rows)).join() !== liveIds.join();

  return { sort, sortLabel: column?.label ?? '', toggleSort, resetSort, resort, sortStale, sections: sorted };
}
