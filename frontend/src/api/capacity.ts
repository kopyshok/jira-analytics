import { api } from './client';
import type {
  QuarterCapacityResponse,
  MandatoryWorkType,
  MandatoryWorkTypeCreate,
  MandatoryWorkTypeUpdate,
} from '../types/api';

// Capacity Reports
export const getTeamCapacity = (
  year: string, quarter: string, teams?: string, includeInactive?: boolean,
) => {
  const params: Record<string, string> = { year, quarter };
  if (teams) params.teams = teams;
  if (includeInactive) params.include_inactive = 'true';
  return api.get<QuarterCapacityResponse[]>('/capacity/team', params);
};

// === Mandatory work types (справочник) ===

export const getMandatoryWorkTypes = (is_active?: boolean) =>
  api.get<MandatoryWorkType[]>(
    '/mandatory-work-types',
    is_active !== undefined ? { is_active: String(is_active) } : undefined,
  );

export const createMandatoryWorkType = (body: MandatoryWorkTypeCreate) =>
  api.post<MandatoryWorkType>('/mandatory-work-types', body);

export const updateMandatoryWorkType = (id: string, body: MandatoryWorkTypeUpdate) =>
  api.patch<MandatoryWorkType>(`/mandatory-work-types/${id}`, body);

export const deleteMandatoryWorkType = (id: string) =>
  api.del<void>(`/mandatory-work-types/${id}`);
