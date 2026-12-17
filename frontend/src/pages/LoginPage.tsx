import { Button, Divider, Form, Input, Typography } from 'antd';
import { QuestionCircleOutlined } from '@ant-design/icons';
import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { getMe, getSsoConfig, login as apiLogin, SSO_LOGIN_URL, type SsoConfig } from '../api/auth';
import { useAuth } from '../hooks/useAuth';
import { trackAction } from '../lib/usage/track';
import HelpDrawer from '../components/shared/HelpDrawer';
import loginHelp from '../../../docs/help/login.md?raw';
import { useAppTheme } from '../contexts/ThemeContext';
import { GlassCard } from '../aurora/primitives/GlassCard';

const { Title } = Typography;

// Почему не удался вход через корпоративный аккаунт (?sso_error= от сервера).
const SSO_ERRORS: Record<string, string> = {
  denied: 'Вход отменён',
  expired: 'Время входа истекло, попробуйте ещё раз',
  email: 'В корпоративном аккаунте нет подтверждённой почты. Обратитесь к администратору',
  inactive: 'Учётная запись отключена. Обратитесь к администратору',
  unavailable: 'Сервер входа недоступен, попробуйте позже',
  failed: 'Не удалось войти через корпоративный аккаунт',
};

interface LoginForm {
  email: string;
  password: string;
}

export default function LoginPage() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const { isAurora } = useAppTheme();
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [sso, setSso] = useState<SsoConfig>({ enabled: false, password_login: true });
  const ssoEnabled = sso.enabled;
  const [params] = useSearchParams();
  const ssoError = params.get('sso_error');

  useEffect(() => {
    // Ошибка — показываем вход по паролю: лучше лишняя форма, чем пустой экран.
    getSsoConfig().then(setSso).catch(() => setSso({ enabled: false, password_login: true }));
  }, []);

  async function onFinish(values: LoginForm) {
    setLoading(true);
    setError(null);
    try {
      await apiLogin(values.email, values.password);
      const profile = await getMe();
      login(profile);
      trackAction('login');
      const redirect =
        profile.role === 'manager' && profile.default_team
          ? `/?teams=${encodeURIComponent(profile.default_team)}`
          : '/';
      navigate(redirect, { replace: true });
    } catch (e) {
      setError((e as Error).message || 'Неверный email или пароль');
    } finally {
      setLoading(false);
    }
  }

  const shownError = error ?? (ssoError ? (Object.hasOwn(SSO_ERRORS, ssoError) ? SSO_ERRORS[ssoError] : SSO_ERRORS.failed) : null);

  const formInner = (
    <Form layout="vertical" onFinish={onFinish} requiredMark={false}>
      {ssoEnabled && (
        <>
          <Button type="primary" size="large" block href={SSO_LOGIN_URL}>
            Войти через корпоративный аккаунт
          </Button>
          {sso.password_login && (
            <Divider plain style={{ fontSize: 12 }}>Вход администратора</Divider>
          )}
        </>
      )}
      {sso.password_login && (
        <>
          <Form.Item name="email" label="Email" rules={[{ required: true, message: 'Введите email' }]}>
            <Input type="email" size="large" />
          </Form.Item>
          {/* Локальный запуск: у администраторов пустой пароль. В рабочей сборке поле обязательно. */}
          <Form.Item name="password" label="Пароль" initialValue="" rules={[{ required: !import.meta.env.DEV, message: 'Введите пароль' }]}>
            <Input.Password size="large" />
          </Form.Item>
        </>
      )}
      {shownError && (
        <div style={{ color: isAurora ? 'var(--bad)' : '#ff4d4f', margin: '16px 0', textAlign: 'center' }}>
          {shownError}
        </div>
      )}
      {sso.password_login && (
        <Form.Item>
          <Button type={ssoEnabled ? 'default' : 'primary'} htmlType="submit" size="large" block loading={loading}>
            Войти
          </Button>
        </Form.Item>
      )}
    </Form>
  );

  if (isAurora) {
    return (
      <div
        style={{
          minHeight: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: 20,
        }}
      >
        <GlassCard style={{ width: 380 }} padding={28}>
          <div
            className="serif"
            style={{ fontSize: 26, fontWeight: 600, textAlign: 'center', marginBottom: 6 }}
          >
            Jira Analytics
          </div>
          <div className="eyebrow" style={{ textAlign: 'center', marginBottom: 24 }}>
            Вход в сервис
          </div>
          {formInner}
          <div style={{ textAlign: 'center', marginTop: 12 }}>
            <Button
              type="text"
              size="small"
              icon={<QuestionCircleOutlined />}
              onClick={() => setHelpOpen(true)}
              style={{ color: 'var(--text-muted)' }}
            >
              Справка
            </Button>
          </div>
        </GlassCard>
        <HelpDrawer
          open={helpOpen}
          onClose={() => setHelpOpen(false)}
          title="Вход в сервис"
          content={loginHelp}
          imageBase="/help-assets/"
        />
      </div>
    );
  }

  return (
    <div
      style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: '#141414',
      }}
    >
      <div style={{ width: 360 }}>
        <Title level={3} style={{ textAlign: 'center', marginBottom: 32, color: '#fff' }}>
          Jira Analytics
        </Title>
        {formInner}
        <div style={{ textAlign: 'center', marginTop: 8 }}>
          <Button
            type="text"
            size="small"
            icon={<QuestionCircleOutlined />}
            onClick={() => setHelpOpen(true)}
            style={{ color: 'rgba(255,255,255,0.55)' }}
          >
            Справка
          </Button>
        </div>
      </div>
      <HelpDrawer
        open={helpOpen}
        onClose={() => setHelpOpen(false)}
        title="Вход в сервис"
        content={loginHelp}
        imageBase="/help-assets/"
      />
    </div>
  );
}
