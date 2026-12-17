import { useState } from 'react';
import { Select } from 'antd';

type Props = {
  label: string;
  title?: string;
  value?: string | null;
  options: { value: string }[];
  onChange: (value: string | null) => void;
};

export default function CustomerSelect({ label, title, value, options, onChange }: Props) {
  const [query, setQuery] = useState('');
  const name = query.trim();
  const matches = name ? options.filter(o => o.value.toLowerCase().includes(name.toLowerCase())) : options;
  const canAdd = name && name.length <= 500 && !matches.some(o => o.value.toLowerCase() === name.toLowerCase());
  return (
    <Select
      size="small"
      aria-label={'Заказчик ' + label}
      title={title}
      style={{ width: '100%', fontSize: 12 }}
      placeholder="Заказчик…"
      allowClear
      value={value ?? undefined}
      labelRender={({ value: name }) => name}
      popupMatchSelectWidth={280}
      showSearch={{ searchValue: query, onSearch: setQuery, filterOption: false }}
      options={canAdd ? [...matches, { value: name, label: `Указать «${name}»` }] : matches}
      notFoundContent={name.length > 500 ? 'Не больше 500 символов' : 'Введите имя заказчика'}
      onOpenChange={open => { if (!open) setQuery(''); }}
      onChange={next => {
        if ((next ?? null) !== (value ?? null)) onChange(next ?? null);
      }}
    />
  );
}
