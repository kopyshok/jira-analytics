import React from 'react';
import { Navigate, Outlet } from 'react-router';
import { AuthProvider } from '../AuthProvider';
import { GlobalTeamFilterProvider } from '../GlobalTeamFilterProvider';
import { GlobalPeriodFilterProvider } from '../shared/GlobalPeriodFilterProvider';
import { useAuth } from '../../hooks/useAuth';
import { AccessClosed } from '../AccessClosed';

export function AuthLayout() {
  return (
    <AuthProvider>
      <AccessGate>
        <GlobalTeamFilterProvider>
          <GlobalPeriodFilterProvider>
            <Outlet />
          </GlobalPeriodFilterProvider>
        </GlobalTeamFilterProvider>
      </AccessGate>
    </AuthProvider>
  );
}

/** Без назначенной роли — только окно «Доступ закрыт», остальное не монтируется.
 *  Пока профиль грузится, оболочку не рисуем: она сразу ходит за данными. */
function AccessGate({ children }: { children: React.ReactNode }) {
  const { user, isLoading } = useAuth();
  if (isLoading) return null;
  if (user?.role === 'no_access') return <AccessClosed />;
  return <>{children}</>;
}

export function ProtectedRoute({ children, adminOnly }: { children: React.ReactNode; adminOnly?: boolean }) {
  const { user, isLoading } = useAuth();
  if (isLoading) return null;
  if (!user) return <Navigate to="/login" replace />;
  if (adminOnly && user.role !== 'admin') return <Navigate to="/" replace />;
  return <>{children}</>;
}
