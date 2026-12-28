import { useEffect, useState } from 'react';
import { Card, Form, Select, Button, Space, App, Collapse, Typography } from 'antd';
import { SaveOutlined } from '@ant-design/icons';
import { useGenericSetting, useSaveGenericSetting } from '../hooks/useSettings';
import { useJiraFields } from '../hooks/useSync';
import PlanFieldListEditor from './settings/PlanFieldListEditor';
import { parsePlanFieldSetting } from '../utils/planFieldSources';

const { Text } = Typography;

interface FieldDef {
  key: string;
  label: string;
  /** Несколько полей Jira списком (альтернативы и слагаемые). */
  multi?: boolean;
  /** Роль в подписи выпадающих списков для экранного диктора. */
  roleTitle?: string;
}

interface FieldGroup {
  panelKey: string;
  title: string;
  subtitle?: string;
  /** Подсказка под полями группы. */
  hint?: string;
  fields: FieldDef[];
}

const GROUPS: FieldGroup[] = [
  {
    panelKey: 'core',
    title: 'Команды и цели',
    fields: [
      { key: 'jira_team_field_id', label: 'Поле продуктовой команды' },
      { key: 'jira_participating_teams_field_id', label: 'Поле участвующих команд' },
      { key: 'jira_goals_field_id', label: 'Поле целей' },
    ],
  },
  {
    panelKey: 'description_extra',
    title: 'Описание задачи (для AI-саммари)',
    subtitle: 'Кастомные поля с целями и текущим поведением — попадают в промпт LLM',
    fields: [
      { key: 'jira_goal_field_id', label: 'Цель задачи' },
      { key: 'jira_current_behavior_field_id', label: 'Текущее поведение' },
    ],
  },
  {
    panelKey: 'planned_hours',
    title: 'Плановые трудозатраты (часы)',
    subtitle: 'На роль можно указать несколько полей. «Альтернатива» — отдельная оценка той же работы: если значения расходятся, оценка помечается спорной, а до выбора действует верхнее поле. «Слагаемые» складываются в одно значение (например, Back + Front) и дальше сравниваются с альтернативами.',
    hint: 'После смены списка полей следующая синхронизация перечитает все задачи из Jira, поэтому займёт больше времени, чем обычно.',
    fields: [
      { key: 'jira_planned_analyst_hours_field_id', label: 'Анализ (часы)', multi: true, roleTitle: 'Анализ' },
      { key: 'jira_planned_dev_hours_field_id',     label: 'Разработка (часы)', multi: true, roleTitle: 'Разработка' },
      { key: 'jira_planned_qa_hours_field_id',      label: 'Тестирование (часы)', multi: true, roleTitle: 'Тестирование' },
      { key: 'jira_planned_opo_hours_field_id',     label: 'ОПЭ (часы)', multi: true, roleTitle: 'ОПЭ' },
    ],
  },
  {
    panelKey: 'involvement_duration',
    title: 'Длительности',
    subtitle: 'Длительность фаз для ресурсного планирования',
    fields: [
      { key: 'jira_duration_analyst_field_id',    label: 'Длительность анализа' },
      { key: 'jira_duration_dev_field_id',        label: 'Длительность разработки' },
      { key: 'jira_duration_qa_field_id',         label: 'Длительность тестирования' },
      { key: 'jira_duration_opo_field_id',        label: 'Длительность ОПЭ' },
    ],
  },
  {
    panelKey: 'prioritization',
    title: 'Приоритизация',
    fields: [
      { key: 'jira_impact_field_id', label: 'Impact' },
      { key: 'jira_risk_field_id',   label: 'Risk' },
    ],
  },
  {
    panelKey: 'project',
    title: 'Проект',
    subtitle: 'Поля карточки проекта и этапа — приходят при каждой синхронизации',
    fields: [
      { key: 'jira_customer_field_id', label: 'Заказчик' },
    ],
  },
  {
    panelKey: 'finance',
    title: 'Финансы проекта',
    subtitle: 'Числовые поля карточки проекта. Выбранное поле становится колонкой в сценарии (переключатель «финансы») и в выгрузке сценария; пустое — колонки нет.',
    hint: 'После выбора или смены поля следующая синхронизация перечитает все задачи из Jira, поэтому займёт больше времени, чем обычно. До неё колонка пустая.',
    fields: [
      { key: 'jira_finance_analysis_cost_field_id',   label: 'Стоимость анализа' },
      { key: 'jira_finance_dev_cost_field_id',        label: 'Стоимость разработки' },
      { key: 'jira_finance_effect_year_field_id',     label: 'Экономический эффект, год' },
      { key: 'jira_finance_saving_year_field_id',     label: 'Экономия в год' },
      { key: 'jira_finance_expected_effect_field_id', label: 'Ожидаемый эффект за год' },
      { key: 'jira_finance_payback_years_field_id',   label: 'Окупаемость проекта, год' },
    ],
  },
  {
    panelKey: 'customer_rating',
    title: 'Оценка заказчика',
    subtitle: 'Шкала 1–5 по трём направлениям',
    fields: [
      { key: 'jira_rating_quality_field_id', label: 'Качество' },
      { key: 'jira_rating_speed_field_id',   label: 'Скорость' },
      { key: 'jira_rating_result_field_id',  label: 'Результат' },
    ],
  },
  {
    panelKey: 'planned_dates',
    title: 'Плановые даты',
    subtitle: 'Зарезервированы под будущий инструмент планирования',
    fields: [
      { key: 'jira_planned_start_date_field_id', label: 'Дата начала' },
      { key: 'jira_planned_end_date_field_id',   label: 'Дата окончания' },
    ],
  },
  {
    panelKey: 'kpi',
    title: 'KPI',
    subtitle: 'Для расчёта коэффициента эффективности сотрудника',
    fields: [
      { key: 'jira_environment_field_id', label: 'Окружение' },
      { key: 'jira_subtype_field_id',     label: 'Подтип' },
      { key: 'jira_cost_type_field_id',   label: 'Тип затрат' },
      { key: 'jira_cycle_time_field_id',  label: 'Фактический Cycle Time' },
      { key: 'jira_direction_field_id',   label: 'Продуктовое направление' },
    ],
  },
  {
    panelKey: 'team-desk',
    title: 'Стол тимлида',
    subtitle: 'Контроль задач в разрезе разработчиков',
    fields: [
      { key: 'jira_developer_field_id', label: 'Разработчик' },
      { key: 'jira_dev_est_field_id',   label: 'Оценка разработки, ч' },
      { key: 'jira_sprint_field_id',    label: 'Спринт' },
    ],
  },
];

const ALL_FIELDS: FieldDef[] = GROUPS.flatMap(g => g.fields);

export default function JiraFieldsCard() {
  const { message } = App.useApp();
  const save = useSaveGenericSetting();
  const jiraFields = useJiraFields();

  // Load each setting. Hooks are called in a stable order from ALL_FIELDS.
  // eslint-disable-next-line react-hooks/rules-of-hooks
  const settings = ALL_FIELDS.map(f => ({ ...f, hook: useGenericSetting(f.key) }));
  const [values, setValues] = useState<Record<string, string>>({});
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    if (loaded) return;
    if (settings.every(s => s.hook.data !== undefined)) {
      const next: Record<string, string> = {};
      settings.forEach(s => { next[s.key] = s.hook.data?.value ?? ''; });
      setValues(next);
      setLoaded(true);
    }
  }, [loaded, settings]);

  // В старой настройке роли поле записано без названия. Подгружаем список полей Jira,
  // чтобы показать название, а не служебный код поля.
  const needFieldNames = loaded && ALL_FIELDS.some(
    f => f.multi && parsePlanFieldSetting(values[f.key]).some(e => !e.name),
  );
  const hasJiraFields = !!jiraFields.data;
  const refetchJiraFields = jiraFields.refetch;
  useEffect(() => {
    if (needFieldNames && !hasJiraFields) refetchJiraFields();
  }, [needFieldNames, hasJiraFields, refetchJiraFields]);

  const fieldOptions = (jiraFields.data ?? []).map(f => ({
    value: f.id,
    label: `${f.name} (${f.id})`,
    name: f.name,
  }));

  const handleSaveAll = () => {
    Promise.all(ALL_FIELDS.map(f =>
      save.mutateAsync({ key: f.key, value: values[f.key] ?? '' })
    )).then(() => message.success('Сохранено'))
      .catch(e => message.error(e.message));
  };

  const renderField = (f: FieldDef) => f.multi ? (
    <Form.Item key={f.key} label={f.label} style={{ marginBottom: 12 }} wrapperCol={{ flex: '1 1 auto' }}>
      <PlanFieldListEditor
        // Редактор держит строки у себя — перемонтируем, когда настройки загрузились.
        key={`${f.key}-${loaded}`}
        roleTitle={f.roleTitle ?? f.label}
        value={values[f.key] ?? ''}
        onChange={v => setValues(prev => ({ ...prev, [f.key]: v }))}
        options={fieldOptions}
        loading={jiraFields.isFetching}
        onOpen={() => { if (!jiraFields.data) jiraFields.refetch(); }}
      />
    </Form.Item>
  ) : (
    <Form.Item key={f.key} label={f.label} style={{ marginBottom: 4 }}>
      <Select
        value={values[f.key] || undefined}
        onChange={v => setValues(prev => ({ ...prev, [f.key]: v || '' }))}
        showSearch
        allowClear
        optionFilterProp="label"
        placeholder={`customfield_XXXXX`}
        options={fieldOptions}
        loading={jiraFields.isFetching}
        onOpenChange={open => {
          if (open && !jiraFields.data) jiraFields.refetch();
        }}
      />
    </Form.Item>
  );

  return (
    <Card
      title="Кастомные поля Jira"
      size="small"
      extra={
        <Button
          size="small"
          icon={<SaveOutlined />}
          onClick={handleSaveAll}
          // Настройки не загрузились — сохранение записало бы пустоту во все поля.
          disabled={!loaded}
          loading={save.isPending}
        >
          Сохранить
        </Button>
      }
    >
      <Form
        layout="horizontal"
        labelAlign="left"
        labelWrap
        labelCol={{ flex: '0 0 260px' }}
        wrapperCol={{ flex: '0 1 420px' }}
      >
        <Collapse
          defaultActiveKey={['core', 'description_extra', 'planned_hours', 'prioritization', 'project', 'finance', 'customer_rating']}
          items={GROUPS.map(g => ({
            key: g.panelKey,
            label: g.title,
            children: (
              <Space orientation="vertical" size={0} style={{ width: '100%' }}>
                {g.subtitle && <Text type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>{g.subtitle}</Text>}
                {g.fields.map(renderField)}
                {g.hint && <Text type="secondary" style={{ fontSize: 12 }}>{g.hint}</Text>}
              </Space>
            ),
          }))}
        />
      </Form>
    </Card>
  );
}
