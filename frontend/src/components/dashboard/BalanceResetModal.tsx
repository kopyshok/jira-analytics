import { useState } from 'react';
import { App, Button, DatePicker, Modal } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { DARK_THEME } from '../../utils/constants';
import { useSetBalanceReset } from '../../hooks/useHoursBalance';

interface Props {
  open: boolean;
  /** Кому ставится сброс: все показанные в виджете или один сотрудник. */
  employeeIds: string[];
  /** «у 12 сотрудников, показанных в виджете» / «у Иванова И.». */
  whom: string;
  /** Действующая дата сброса (ГГГГ-ММ-ДД), если есть. */
  currentDate?: string | null;
  /** Есть ли что убирать: сброс стоит хотя бы у одного из сотрудников. */
  canClear: boolean;
  onClose: () => void;
}

export default function BalanceResetModal({
  open, employeeIds, whom, currentDate, canClear, onClose,
}: Props) {
  const { message } = App.useApp();
  const [picked, setPicked] = useState<Dayjs | null>(null);
  const reset = useSetBalanceReset();
  const value = picked ?? (currentDate ? dayjs(currentDate) : dayjs());

  const close = () => {
    setPicked(null);
    onClose();
  };

  const apply = async (resetDate: string | null) => {
    try {
      await reset.mutateAsync({ employee_ids: employeeIds, reset_date: resetDate });
      message.success(resetDate ? 'Отклонения сброшены' : 'Сброс убран');
      close();
    } catch (e) {
      // Сервер объясняет отказ словами (например, дата раньше начала учёта).
      message.error((e as Error).message || 'Не удалось сохранить сброс');
    }
  };

  return (
    <Modal
      open={open}
      onCancel={close}
      title="Сброс отклонений до даты"
      destroyOnHidden
      footer={[
        <Button key="cancel" onClick={close}>Отмена</Button>,
        canClear && (
          <Button key="clear" danger loading={reset.isPending} onClick={() => apply(null)}>
            Убрать сброс
          </Button>
        ),
        <Button
          key="ok"
          type="primary"
          loading={reset.isPending}
          onClick={() => apply(value.format('YYYY-MM-DD'))}
        >
          Сбросить
        </Button>,
      ]}
    >
      <p style={{ color: DARK_THEME.textMuted, fontSize: 13, marginBottom: 16 }}>
        Переработки, недоработки и автоотгулы до выбранной даты перестанут учитываться {whom}.
        Счёт баланса начнётся с этой даты. Дату можно изменить или убрать — прежние
        цифры вернутся.
      </p>
      <div style={{ color: DARK_THEME.textPrimary, fontSize: 13, marginBottom: 6 }}>
        Считать отклонения с
      </div>
      <DatePicker
        value={value}
        onChange={(d) => setPicked(d)}
        allowClear={false}
        format="DD.MM.YYYY"
        style={{ width: 180 }}
      />
    </Modal>
  );
}
