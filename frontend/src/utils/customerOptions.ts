import type { EmployeeResponse } from '../types/api';

type WithCustomer = { customer?: string | null };

/** У заказчика может не быть карточки сотрудника. Берём знакомые имена только из текущей выдачи. */
export function customerOptions(employees: EmployeeResponse[], rows?: (WithCustomer & { children?: WithCustomer[] })[]) {
  const names = new Set(employees.filter(e => e.is_active).map(e => e.display_name));
  for (const row of rows ?? []) {
    if (row.customer) names.add(row.customer);
    for (const stage of row.children ?? []) {
      if (stage.customer) names.add(stage.customer);
    }
  }
  return [...names].sort((a, b) => a.localeCompare(b, 'ru')).map(value => ({ value }));
}
