import { useMemo, useRef, useState, type CSSProperties } from 'react';
import { Select, theme } from 'antd';
import './CategoryPicker.css';
import { SearchOutlined } from '@ant-design/icons';

type Option = { value: string; label: string };
type Group = { label: string; options: Option[] };
const archived = new Set(['archive', 'archive_target']);
const normalize = (s: string) => s.toLowerCase().replaceAll('ё', 'е');

export function rememberChoice(key: string, code: string | null) {
  if (!code || archived.has(code)) return;
  try {
    const counts = JSON.parse(localStorage.getItem(key) || '{}');
    counts[code] = (counts[code] || 0) + 1;
    localStorage.setItem(key, JSON.stringify(counts));
  } catch { /* Сохранение категории не зависит от доступности локальной истории. */ }
}

type Props = {
  options: Option[];
  value?: string;
  placeholder: string;
  onChange: (value?: string) => void;
  storageKey: string;
  recommendation?: string;
  parentKey?: string | null;
  style?: CSSProperties;
  small?: boolean;
};

export function CategoryPicker({ options, value, placeholder, onChange, storageKey, recommendation, parentKey, style, small }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(320);
  const [open, setOpen] = useState(false);
  const { token } = theme.useToken();
  const groups = useMemo(() => {
    if (!open) return options.filter(o => o.value === value);
    let counts: Record<string, number> = {};
    try { counts = JSON.parse(localStorage.getItem(storageKey) || '{}') ?? {}; } catch { /* без истории */ }
    const sorted = [...options].sort((a,b) => a.label.localeCompare(b.label, 'ru'));
    const active = sorted.filter(o => !archived.has(o.value));
    const suggested = active.filter(o => o.value === recommendation && recommendation !== value);
    const rest = active.filter(o => !suggested.includes(o));
    const frequent = rest.filter(o => counts[o.value] > 0).sort((a,b) => counts[b.value] - counts[a.value]).slice(0,3);
    const sections: Group[] = [
      { label: parentKey ? 'Рекомендуется · ' + parentKey : 'Рекомендуется', options: suggested },
      { label: 'Часто используемые', options: frequent },
      { label: 'Все категории', options: rest.filter(o => !frequent.includes(o)) },
      { label: 'Архивные категории', options: sorted.filter(o => archived.has(o.value)) },
    ];
    return sections.filter(s => s.options.length);
  }, [open, options, recommendation, value, parentKey, storageKey]);

  return <div ref={box} style={{flex:1,minWidth:0}}>
    <Select<string, Option | Group>
      style={{...style, width:'100%', ...(open ? {opacity:1} : {})}}
      aria-label="Поиск категории"
      size={small ? 'small' : 'middle'}
      allowClear={small}
      value={value}
      placeholder={open ? 'Поиск категории…' : placeholder}
      suffixIcon={open ? <SearchOutlined /> : undefined}
      labelRender={({value: code}) => options.find(o => o.value === code)?.label ?? String(code)}
      onChange={onChange}
      onOpenChange={next => {
        if (next && box.current) {
          const rect = box.current.getBoundingClientRect();
          setHeight(Math.max(144, Math.min(560, Math.floor(Math.max(rect.top, window.innerHeight - rect.bottom) - 36))));
        }
        setOpen(next);
      }}
      showSearch={{ filterOption: (text, option) => !!option && 'value' in option &&
        normalize(text).trim().split(/\s+/).every(word => normalize(option.label).includes(word)) }}
      classNames={{popup:{root:'category-quick-menu'}}}
      virtual={false}
      popupMatchSelectWidth={Math.min(392, window.innerWidth - 32)}
      listHeight={height}
      notFoundContent="Категория не найдена"
      options={groups}
      optionRender={option => <div style={{
        whiteSpace:'normal', overflowWrap:'anywhere', lineHeight:'20px',
        ...(option.value === recommendation && option.value !== value ? { color:token.colorPrimaryText, fontWeight:600 } : {}),
      }}>{option.label}</div>}
    />
  </div>;
}
