import { useState } from 'react';
import { Button, Checkbox, Typography } from 'antd';
import { addHours, format, total, type Hours, type QuarterData } from '../hooks/useQuarterHours';

export default function TeamEstimateSuggestions({ stages, source, onUse }: {
  source?: string;
  stages: QuarterData['stages'];
  onUse: (h: Hours) => void;
}) {
  const [picked, setPicked] = useState<string[]>(source ? [source] : []);
  const sums = addHours(stages.filter(s => picked.includes(s.key)).map(s => s.hours));
  if (!stages.length) return null;
  return <details className="qh-stages">
    <summary>{source ? 'Часы подставлены из эпика ' + source : 'Подсказка по открытым эпикам · ' + stages.length}</summary>
    <div style={{ maxHeight: 180, overflowY: 'auto' }}>
      {stages.map(s => <div className="qh-stage" key={s.key}>
        <Checkbox disabled={!total(s.hours)} checked={picked.includes(s.key)}
          onChange={e => setPicked(e.target.checked ? [...picked, s.key] : picked.filter(k => k !== s.key))}>
          {s.key} · {s.title}
        </Checkbox>
        <span>{total(s.hours) ? format(total(s.hours)) + ' ч' : 'Без оценки'}</span>
      </div>)}
    </div>
    <Button size="small" disabled={!total(sums)} onClick={() => onUse(sums)}>
      Подставить {format(total(sums))} ч
    </Button>
    <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 10 }}>
      Часы можно изменить. Выбор эпиков в план не записывается.
    </Typography.Text>
  </details>;
}
