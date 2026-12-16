import { useState, useEffect, useCallback, useRef, type ReactNode } from 'react';
import { useMutation } from '@tanstack/react-query';
import { App } from 'antd';
import { GlobalPeriodContext, type GlobalPeriod } from '../../hooks/useGlobalPeriod';
import { api } from '../../api/client';
import { useAuth } from '../../hooks/useAuth';

const CURRENT = (() => {
  const d = new Date();
  return {
    year: d.getFullYear(),
    quarter: Math.floor(d.getMonth() / 3) + 1,
    month: d.getMonth() + 1,
  };
})();

export function GlobalPeriodFilterProvider({ children }: { children: ReactNode }) {
  const userId = useAuth().user?.id;
  const { message } = App.useApp();
  const [period, setPeriodState] = useState<GlobalPeriod>(CURRENT);
  const latest = useRef<GlobalPeriod | null>(null);

  // Быстрые переходы показываем сразу, но записываем в профиль строго по порядку.
  const { mutateAsync: save, isPending: saving } = useMutation({
    scope: { id: `period-${userId}` },
    mutationFn: async (p: GlobalPeriod) => {
      if (latest.current === p) await api.put('/users/me/period', p);
    },
  });

  useEffect(() => {
    if (!userId) return;
    const controller = new AbortController();
    api.get<GlobalPeriod>('/users/me/period', undefined, controller.signal).then((p) => {
      if (!controller.signal.aborted && !latest.current && p?.year && p.quarter) {
        setPeriodState({ year: p.year, quarter: p.quarter, month: p.month });
      }
    }).catch(() => { /* ignore */ });
    return () => {
      controller.abort();
      latest.current = null;
    };
  }, [userId]);

  const setPeriod = useCallback(async (p: GlobalPeriod) => {
    latest.current = p;
    setPeriodState(p);
    try {
      await save(p);
    } catch {
      if (latest.current === p) message.error('Не удалось сохранить выбранный период');
    }
  }, [save, message]);

  return (
    <GlobalPeriodContext.Provider value={{
      period, setPeriod, saving,
      queryParams: { year: period.year, quarter: period.quarter, month: period.month },
    }}>
      {children}
    </GlobalPeriodContext.Provider>
  );
}
