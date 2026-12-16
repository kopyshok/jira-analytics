import { api } from './client';
import type { ScopeProjectResponse, ScopeProjectBatchResponse } from '../types/api';

// Scope Projects
export const getScopeProjects = () => api.get<ScopeProjectResponse[]>('/scope/projects');
export const removeScopeProject = (key: string) => api.del(`/scope/projects/${key}`);
export const batchScopeProjects = (data: { add: string[]; remove: string[] }) =>
  api.post<ScopeProjectBatchResponse>('/scope/projects/batch', data);
