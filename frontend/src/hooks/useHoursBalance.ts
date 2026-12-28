import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { useGlobalTeamFilter } from './useGlobalTeamFilter';
import { useGlobalPeriod } from './useGlobalPeriod';
import { useAppearanceSettings } from '../contexts/AppearanceContext';
import type {
  HoursBalanceResponse,
  HoursBalanceDetailResponse,
} from '../types/api';

export function useHoursBalance() {
  const { selectedTeams, selectedSubgroups } = useGlobalTeamFilter();
  // Баланс копится с начала года, а состав берётся на выбранный квартал.
  const { period: { year, quarter } } = useGlobalPeriod();
  const appearance = useAppearanceSettings();
  const lagDays = appearance.hours_balance_lag_days;
  return useQuery<HoursBalanceResponse>({
    queryKey: ['dashboard', 'hours-balance', selectedTeams, selectedSubgroups, lagDays, year, quarter],
    queryFn: ({ signal }) => {
      const params: Record<string, string> = {
        lag_days: String(lagDays), year: String(year), quarter: String(quarter),
      };
      if (selectedTeams.length > 0) params.teams = selectedTeams.join(',');
      if (selectedSubgroups.length > 0) params.subgroups = selectedSubgroups.join(',');
      return api.get<HoursBalanceResponse>(
        '/analytics/dashboard/hours-balance',
        params,
        signal,
      );
    },
    staleTime: 60_000,
    retry: 1,
  });
}

export function useHoursBalanceDetail(
  employeeId: string | null,
) {
  const { selectedTeams, selectedSubgroups } = useGlobalTeamFilter();
  const appearance = useAppearanceSettings();
  const lagDays = appearance.hours_balance_lag_days;
  return useQuery<HoursBalanceDetailResponse>({
    queryKey: ['dashboard', 'hours-balance', 'detail', employeeId, lagDays, selectedTeams, selectedSubgroups],
    queryFn: ({ signal }) => {
      const params: Record<string, string> = { lag_days: String(lagDays) };
      if (selectedTeams.length > 0) params.teams = selectedTeams.join(',');
      if (selectedSubgroups.length > 0) params.subgroups = selectedSubgroups.join(',');
      return api.get<HoursBalanceDetailResponse>(
        `/analytics/dashboard/hours-balance/${employeeId}`,
        params,
        signal,
      );
    },
    enabled: employeeId !== null,
    staleTime: 60_000,
    retry: 1,
  });
}

const BALANCE_KEY = ['dashboard', 'hours-balance'];

/** Сброс отклонений до даты у перечисленных сотрудников; без даты — убрать сброс. */
export function useSetBalanceReset() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { employee_ids: string[]; reset_date: string | null }) =>
      api.put('/analytics/dashboard/hours-balance/reset', body),
    onSuccess: () => qc.invalidateQueries({ queryKey: BALANCE_KEY }),
  });
}

/** Отметить переработку дня оплаченной или снять отметку. */
export function useSetPaidDay(employeeId: string | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { day: string; paid: boolean }) =>
      api.put(`/analytics/dashboard/hours-balance/${employeeId}/paid-days`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: BALANCE_KEY }),
  });
}
