import { useEffect, useState } from 'react';
import { App, Button, Card, DatePicker, Input, Select, Space, Switch, Typography } from 'antd';
import { useQueryClient } from '@tanstack/react-query';
import dayjs, { type Dayjs } from 'dayjs';
import { api } from '../../api/client';
import { getGenericSetting, saveGenericSetting } from '../../api/settings';
import { invalidateForEntities } from '../../hooks/useEventStream';
import { OPO_CUTOFF_KEY } from '../../hooks/useOpoCutoff';

const KEY = 'planning_multi_team_by_epics';
const RESULTS_KEY = 'planning_quarter_results';

const CUTOFF_OPTIONS = (() => {
  const nowYear = new Date().getFullYear();
  const out: { value: string; label: string }[] = [];
  for (let y = nowYear - 1; y <= nowYear + 3; y += 1) {
    for (let q = 1; q <= 4; q += 1) out.push({ value: `${y}Q${q}`, label: `${q} кв. ${y}` });
  }
  return out;
})();

export default function PlanningSettingsTab() {
  const { notification } = App.useApp();
  const qc = useQueryClient();
  const [enabled, setEnabled] = useState(true);
  const [loading, setLoading] = useState(true);
  const [resultsOn, setResultsOn] = useState(false);
  const [cutoff, setCutoff] = useState<string | undefined>(undefined);
  const [mgmtStart, setMgmtStart] = useState<Dayjs | null>(null);
  const [mgmtPhrase, setMgmtPhrase] = useState('');
  const [mgmtSaving, setMgmtSaving] = useState(false);

  useEffect(() => {
    api.get<{ start: string | null; phrase: string }>('/settings/mgmt-hours').then((r) => {
      setMgmtStart(r.start ? dayjs(r.start) : null);
      setMgmtPhrase(r.phrase);
    });
    getGenericSetting(KEY)
      .then((r) => setEnabled(r.value === null || r.value.toLowerCase() !== 'false'))
      .finally(() => setLoading(false));
    getGenericSetting(OPO_CUTOFF_KEY).then((r) => setCutoff(r.value || undefined));
    getGenericSetting(RESULTS_KEY).then((r) => setResultsOn(r.value?.toLowerCase() === 'true'));
  }, []);

  const toggleResults = async (next: boolean) => {
    setResultsOn(next);
    try {
      await saveGenericSetting(RESULTS_KEY, next ? 'true' : 'false');
      void qc.invalidateQueries({ queryKey: ['ui-config', 'quarter-results'] });
      void qc.invalidateQueries({ queryKey: ['planning'] });
      void qc.invalidateQueries({ queryKey: ['dashboard-projects'] });
      notification.success({ title: 'Сохранено' });
    } catch (e) {
      setResultsOn(!next);
      notification.error({ title: 'Ошибка', description: (e as Error).message });
    }
  };

  const saveCutoff = async (next?: string) => {
    const prev = cutoff;
    setCutoff(next);
    try {
      await saveGenericSetting(OPO_CUTOFF_KEY, next ?? '');
      void qc.invalidateQueries({ queryKey: [OPO_CUTOFF_KEY] });
      void qc.invalidateQueries({ queryKey: ['backlog'] });
      void qc.invalidateQueries({ queryKey: ['planning'] });
      notification.success({ title: 'Сохранено' });
    } catch (e) {
      setCutoff(prev);
      notification.error({ title: 'Ошибка', description: (e as Error).message });
    }
  };

  const saveMgmt = async () => {
    setMgmtSaving(true);
    try {
      await api.put('/settings/mgmt-hours', {
        start: mgmtStart ? mgmtStart.format('YYYY-MM-DD') : null,
        phrase: mgmtPhrase.trim(),
      });
      // Правило меняет факт проектов, этапов, отчётов и KPI — перечитать всё открытое.
      invalidateForEntities(['issues', 'planning'], qc);
      void qc.invalidateQueries({ queryKey: ['analytics-report'] });
      notification.success({ title: 'Сохранено' });
    } catch (e) {
      notification.error({ title: 'Ошибка', description: (e as Error).message });
    } finally {
      setMgmtSaving(false);
    }
  };

  const toggle = async (next: boolean) => {
    setEnabled(next);
    try {
      await saveGenericSetting(KEY, next ? 'true' : 'false');
      void qc.invalidateQueries({ queryKey: ['backlog'] });
      void qc.invalidateQueries({ queryKey: ['planning'] });
      notification.success({ title: 'Сохранено' });
    } catch (e) {
      setEnabled(!next);
      notification.error({ title: 'Ошибка', description: (e as Error).message });
    }
  };

  return (
    <Card title="Планирование">
      <Space orientation="vertical" size={12} style={{ width: '100%' }}>
        <Space align="start" size={12}>
          <Switch checked={enabled} loading={loading} onChange={toggle} />
          <Space orientation="vertical" size={2}>
            <Typography.Text strong>
              Мультикомандные RFA планировать только по Эпикам
            </Typography.Text>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              Если над задачей работает несколько команд, взять её в сценарий целиком нельзя —
              каждая команда планирует свой Эпик. Переключатель режима у такой RFA заблокирован.
            </Typography.Text>
          </Space>
        </Space>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          Мультикомандной считается задача, у которой участвующих команд больше одной либо
          единственная участвующая команда не совпадает с продуктовой. Список участников берётся
          из поля Jira, указанного в разделе «Поля Jira».
        </Typography.Text>

        <Space align="start" size={12}>
          <Select
            allowClear
            placeholder="ОПЭ планируем всегда"
            style={{ width: 200 }}
            value={cutoff}
            options={CUTOFF_OPTIONS}
            onChange={(v) => saveCutoff(v || undefined)}
          />
          <Space orientation="vertical" size={2}>
            <Typography.Text strong>ОПЭ не планируем начиная с квартала</Typography.Text>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              С выбранного квартала этап ОПЭ пропадает из целевых задач, сценариев,
              ресурсного планирования и выгрузок. Часы ОПЭ не теряются: они уходят в Анализ
              и Разработку по доле, заданной у задачи. Кварталы до отсечки остаются как были.
            </Typography.Text>
          </Space>
        </Space>

        <Space align="start" size={12}>
          <Switch checked={resultsOn} loading={loading} onChange={toggleResults}
            aria-label="Результаты квартала в сценариях" />
          <Space orientation="vertical" size={2}>
            <Typography.Text strong>Результаты квартала в сценариях</Typography.Text>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              Команда отмечает, какие проекты сдаст в квартале, а сервис сверяет это с Jira.
              Пока выключено, скрыты и не считаются: строка «Результаты квартала» и кнопка
              «Результат» в сценарии, окно сдачи при утверждении, связь этапов в «Целевых задачах»,
              итоги команд на дашборде. Сохранённые отметки не удаляются и вернутся после включения.
            </Typography.Text>
          </Space>
        </Space>

        <Space orientation="vertical" size={6} style={{ width: '100%' }}>
          <Typography.Text strong>Часы управления на эпиках</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            В конце месяца управленческое время распределяют списаниями прямо на эпики и инициативы.
            Такие часы не идут в факт проектов и этапов и не участвуют в KPI своевременности —
            показываются отдельно: «Управление» у проекта, категория «Управление (распределено)»
            и отчёт «Часы управления» в Аналитике. У сотрудника в списанном за месяц они остаются.
          </Typography.Text>
          <Space wrap align="end" size={12}>
            <label>
              <div style={{ fontSize: 12 }}>Списано не раньше</div>
              <DatePicker
                value={mgmtStart}
                onChange={setMgmtStart}
                format="DD.MM.YYYY"
                placeholder="с любой даты"
                style={{ width: 160 }}
              />
            </label>
            <label>
              <div style={{ fontSize: 12 }}>Комментарий содержит</div>
              <Input
                value={mgmtPhrase}
                onChange={(e) => setMgmtPhrase(e.target.value)}
                maxLength={200}
                placeholder="любой комментарий"
                style={{ width: 360 }}
              />
            </label>
            <Button type="primary" loading={mgmtSaving} onClick={saveMgmt}>Сохранить</Button>
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            Условия действуют вместе; пустое условие не ограничивает. Оба пустые — правило
            выключено, и все часы на эпиках снова считаются фактом проекта.
          </Typography.Text>
        </Space>
      </Space>
    </Card>
  );
}
