import type { CSSProperties } from 'react';
import { Tag, Tooltip } from 'antd';
import type { MultiTeamProgress } from '../../types/api';
import { progressLabel, progressTone, teamTakeLine, type ProgressTone } from '../../utils/multiTeamProgress';
import { plural } from '../../utils/plural';

// Цвета — токены темы: в светлой и тёмной теме свои значения.
const TONE_STYLE: Record<ProgressTone, CSSProperties> = {
  none: { color: 'var(--text-muted, #8c8c8c)' },
  neutral: {},
  alert: {
    color: '#1f1600',
    // --warn-fill — заливка под тёмный текст там, где --warn затемнён ради цветного текста (светлые обложки).
    background: 'var(--warn-fill, var(--warn, #fbbf24))',
    borderColor: 'var(--warn-fill, var(--warn, #fbbf24))',
    fontWeight: 600,
  },
  done: {
    color: 'var(--good, #34d399)',
    background: 'color-mix(in srgb, var(--good, #34d399) 14%, transparent)',
    borderColor: 'color-mix(in srgb, var(--good, #34d399) 45%, transparent)',
  },
};

const COMPACT: CSSProperties = { fontSize: 10, padding: '0 4px', lineHeight: '18px' };

/** Плашка «в плане у K из N · было у M» мультикомандной RFA; в подсказке — все команды со статусами. */
export default function MultiTeamProgressTag({
  progress,
  compact = false,
}: {
  progress: MultiTeamProgress;
  /** Мелкая — для строки сценария, рядом с такими же метками. */
  compact?: boolean;
}) {
  const tone = progressTone(progress);
  return (
    <Tooltip
      title={
        <div>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>
            В плане у {progress.taken} из {progress.total} {plural(progress.total, 'команды', 'команд', 'команд')}
            {progress.past > 0 && `, было раньше у ${progress.past}`}
          </div>
          {progress.teams.map((t) => (
            <div key={t.team}>{teamTakeLine(t)}</div>
          ))}
        </div>
      }
    >
      <Tag
        // Строка сценария переключает включение по щелчку — плашка его не ловит.
        onClick={(e) => e.stopPropagation()}
        style={{ marginInlineEnd: 0, ...(compact ? COMPACT : null), ...TONE_STYLE[tone] }}
      >
        {progressLabel(progress)}
      </Tag>
    </Tooltip>
  );
}
