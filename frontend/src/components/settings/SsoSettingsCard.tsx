import { useState } from 'react';
import { App, Button, Card, Checkbox, Form, Input, Space, Typography } from 'antd';
import { ApiOutlined, SaveOutlined } from '@ant-design/icons';
import { BASE_URL } from '../../api/client';
import { useSaveSsoSettings, useSsoSettings, useTestSsoSettings } from '../../hooks/useSettings';

const { Text, Paragraph } = Typography;

/** Адрес, на который Keycloak вернёт сотрудника; его же вписывают в Keycloak. */
const defaultRedirectUri = () =>
  new URL(`${BASE_URL}/auth/sso/callback`, window.location.origin).href;

interface FormValues {
  enabled: boolean;
  password_login_off: boolean;
  issuer: string;
  client_id: string;
  client_secret: string;
  redirect_uri: string;
}

/** Вход через корпоративный Keycloak: включение и все параметры приложения. */
export default function SsoSettingsCard() {
  const { message } = App.useApp();
  const settings = useSsoSettings();
  const save = useSaveSsoSettings();
  const test = useTestSsoSettings();
  const [form] = Form.useForm<FormValues>();
  const [loaded, setLoaded] = useState(false);
  const redirectUri = Form.useWatch('redirect_uri', form);
  const enabled = Form.useWatch('enabled', form);

  if (settings.data && !loaded) {
    form.setFieldsValue({
      enabled: settings.data.enabled,
      password_login_off: settings.data.password_login_off,
      issuer: settings.data.issuer ?? '',
      client_id: settings.data.client_id ?? '',
      client_secret: '',
      redirect_uri: settings.data.redirect_uri ?? defaultRedirectUri(),
    });
    setLoaded(true);
  }

  const handleSave = (v: FormValues) => {
    save.mutate(
      {
        enabled: v.enabled,
        password_login_off: v.enabled && v.password_login_off,
        issuer: v.issuer,
        client_id: v.client_id,
        redirect_uri: v.redirect_uri,
        ...(v.client_secret ? { client_secret: v.client_secret } : {}),
      },
      {
        onSuccess: (saved) => {
          form.setFieldValue('client_secret', '');
          form.setFieldValue('password_login_off', saved.password_login_off);
          test.reset();
          message.success('Настройки сохранены');
        },
        onError: (e) => {
          form.setFieldValue('password_login_off', settings.data?.password_login_off ?? false);
          message.error(e.message);
        },
      },
    );
  };

  const handleTest = () => {
    test.mutate(undefined, {
      onSuccess: (r) => (r.connected
        ? message.success('Keycloak отвечает, адрес верный')
        : message.error(r.error || 'Не удалось связаться с Keycloak')),
      onError: (e) => message.error(e.message),
    });
  };

  return (
    <Card title="Корпоративный вход" size="small" loading={settings.isLoading}>
      <Paragraph type="secondary">
        Сотрудники входят кнопкой «Войти через корпоративный аккаунт» под логином компании.
        Новый сотрудник получает учётную запись «Без доступа» и видит список администраторов;
        роль назначается в «Пользователях». Пока вход включён, по паролю входят только администраторы.
      </Paragraph>
      <Form form={form} layout="vertical" onFinish={handleSave} disabled={save.isPending}
        style={{ maxWidth: 560 }} autoComplete="off">
        <Form.Item name="enabled" valuePropName="checked">
          <Checkbox>Включить вход через корпоративный аккаунт</Checkbox>
        </Form.Item>
        <Form.Item name="password_login_off" valuePropName="checked"
          extra={(
            <>
              Форма с паролем исчезнет с экрана входа, войти можно будет только через Keycloak.
              Включить можно, только войдя в сервис через корпоративный аккаунт.
              Если Keycloak перестанет работать, сисадмин вернёт пароль администраторам
              командой из инструкции. Снятая галочка «Включить вход» тоже возвращает пароль всем.
            </>
          )}>
          <Checkbox disabled={!enabled}>Отключить вход по паролю для всех, включая администраторов</Checkbox>
        </Form.Item>
        <Form.Item name="issuer" label="Адрес области Keycloak"
          extra="Например, https://keycloak.example.ru/realms/company">
          <Input placeholder="https://keycloak.example.ru/realms/company" />
        </Form.Item>
        <Form.Item name="client_id" label="Номер приложения (Client ID)">
          <Input placeholder="jira-analytics" />
        </Form.Item>
        <Form.Item name="client_secret" label="Секрет приложения (Client secret)"
          extra="В Keycloak: приложение → вкладка Credentials">
          <Input.Password
            autoComplete="new-password"
            placeholder={settings.data?.has_secret ? 'Секрет сохранён (введите новый для замены)' : 'Секрет'}
          />
        </Form.Item>
        <Form.Item name="redirect_uri" label="Адрес возврата"
          extra={(
            <>
              Впишите его в Keycloak в «Valid redirect URIs»:{' '}
              {redirectUri && <Text copyable>{redirectUri}</Text>}
            </>
          )}>
          <Input />
        </Form.Item>
        <Space>
          <Button type="primary" htmlType="submit" icon={<SaveOutlined />} loading={save.isPending}>
            Сохранить
          </Button>
          <Button icon={<ApiOutlined />} onClick={handleTest} loading={test.isPending} disabled={false}>
            Проверить подключение
          </Button>
        </Space>
      </Form>
      <Paragraph type="secondary" style={{ marginTop: 16, marginBottom: 0 }}>
        В Keycloak у приложения должны быть включены Client authentication и Standard flow.
        Почта сотрудников должна быть подтверждённой: для учёток из корпоративного каталога
        включите «Trust email» у подключения каталога.
      </Paragraph>
    </Card>
  );
}
