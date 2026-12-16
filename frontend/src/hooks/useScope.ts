import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { getScopeProjects, removeScopeProject } from '../api/scope';

export const useScopeProjects = () =>
  useQuery({ queryKey: ['scope', 'projects'], queryFn: getScopeProjects });

export const useRemoveScopeProject = () => {
  const qc = useQueryClient();
  return useMutation({ mutationFn: removeScopeProject, onSuccess: () => qc.invalidateQueries({ queryKey: ['scope', 'projects'] }) });
};
