import { LockOutlined } from '@ant-design/icons';
import { Button, Space } from 'antd';
import { useEffect, useState } from 'react';
import { listAdmins, SSO_OTHER_ACCOUNT_URL, type AdminContact } from '../api/auth';
import { useAppTheme } from '../contexts/ThemeContext';
import { useAuth } from '../hooks/useAuth';
import { GlassCard } from '../aurora/primitives/GlassCard';

/**
 * Окно для вошедшего через корпоративный аккаунт, которому ещё не назначили
 * роль. Разделы закрыты и на сервере; здесь — только к кому обратиться.
 */
export function AccessClosed() {
  const { user, logout } = useAuth();
  const { isAurora } = useAppTheme();
  const [admins, setAdmins] = useState<AdminContact[] | null>(null);

  useEffect(() => {
    listAdmins().then(setAdmins).catch(() => setAdmins([]));
  }, []);

  const muted = isAurora ? 'var(--text-muted)' : 'rgba(255,255,255,0.65)';
  const inner = (
    <div style={{ textAlign: 'center' }}>
      <LockOutlined style={{ fontSize: 32, color: muted, marginBottom: 12 }} />
      <div style={{ fontSize: 22, fontWeight: 600, marginBottom: 8 }}>Доступ закрыт</div>
      <div style={{ color: muted, marginBottom: 20 }}>
        Вы вошли как {user?.display_name} ({user?.email}). Учётная запись создана,
        но права ещё не назначены. Обратитесь к администратору:
      </div>
      <div style={{ textAlign: 'left', marginBottom: 24 }}>
        {admins === null && <div style={{ color: muted }}>Загрузка…</div>}
        {admins?.length === 0 && (
          <div style={{ color: muted }}>Список администраторов недоступен.</div>
        )}
        {admins?.map((a) => (
          <div key={a.email} style={{ padding: '6px 0' }}>
            <div>{a.display_name}</div>
            <a href={`mailto:${a.email}`}>{a.email}</a>
          </div>
        ))}
      </div>
      <Space>
        <Button onClick={() => window.location.reload()}>Проверить снова</Button>
        <Button onClick={() => void logout()}>Выйти</Button>
      </Space>
      <div style={{ marginTop: 12 }}>
        <Button type="link" size="small" href={SSO_OTHER_ACCOUNT_URL}>
          Войти под другой учётной записью
        </Button>
      </div>
    </div>
  );

  return (
    <div
      style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 20,
        ...(isAurora ? {} : { background: '#141414', color: '#fff' }),
      }}
    >
      {isAurora ? (
        <GlassCard style={{ width: 420 }} padding={28}>{inner}</GlassCard>
      ) : (
        <div style={{ width: 420 }}>{inner}</div>
      )}
    </div>
  );
}
