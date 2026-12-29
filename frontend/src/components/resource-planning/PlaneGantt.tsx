import { useMemo, useState } from 'react';
import type { AssignmentOut, ScheduledBlock, EmployeeLoadOut } from '../../api/resourcePlanning';
import type { EmployeeResponse } from '../../types/api';
import { quarterBounds } from '../../utils/gantt';
import PlaneSidebar, { type PlaneFilters } from './PlaneSidebar';
import css from './PlaneGantt.module.css';
import { plural } from '../../utils/plural';

interface Props {
  assignments: AssignmentOut[];
  blocks: ScheduledBlock[];
  employees: EmployeeResponse[];
  employeeLoad?: EmployeeLoadOut[];
  quarter: string;
  year: number;
  planLabel?: string | null;
  onAssignmentClick: (id: string) => void;
}

// Deterministic avatar color per name
const AVATAR_COLORS = [
  '#6366f1', '#10b981', '#f59e0b', '#8b5cf6',
  '#ec4899', '#06b6d4', '#84cc16', '#f97316',
];

function avatarColor(name: string | null): string {
  if (!name) return '#52525b';
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) | 0;
  return AVATAR_COLORS[Math.abs(hash) % AVATAR_COLORS.length];
}

function initials(name: string | null): string {
  if (!name) return '?';
  const parts = name.trim().split(/\s+/);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return name.slice(0, 2).toUpperCase();
}

const PHASE_ROLE_MAP: Record<string, string> = {
  analyst: 'analyst',
  dev: 'dev',
  qa: 'qa',
  opo: 'opo',
};

const PHASE_META: Record<string, { letter: string; label: string }> = {
  analyst: { letter: 'А', label: 'Аналитик' },
  dev: { letter: 'Р', label: 'Разработчик' },
  qa: { letter: 'Т', label: 'Тестировщик' },
  opo: { letter: 'О', label: 'ОПЭ' },
};

const RU_MONTHS_SHORT = ['Янв', 'Фев', 'Мар', 'Апр', 'Май', 'Июн', 'Июл', 'Авг', 'Сен', 'Окт', 'Ноя', 'Дек'];

type WeekEntry = {
  label: string;
  leftPct: number;
  widthPct: number;
  isTodayWeek: boolean;
};

type MonthGroup = {
  label: string;
  weeks: WeekEntry[];
};

function buildWeekGroups(start: Date, end: Date): MonthGroup[] {
  const totalMs = end.getTime() - start.getTime();

  // Collect weeks
  const d = new Date(start);
  // Snap to Monday
  const dow = d.getDay();
  if (dow !== 1) d.setDate(d.getDate() - ((dow + 6) % 7));

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  const allWeeks: WeekEntry[] = [];
  let weekNum = 1;
  while (d <= end) {
    const wStart = new Date(d);
    const wEnd = new Date(d);
    wEnd.setDate(wEnd.getDate() + 6);

    const clampStart = wStart < start ? new Date(start) : wStart;
    const clampEnd = wEnd > end ? new Date(end) : wEnd;

    const leftMs = clampStart.getTime() - start.getTime();
    const widthMs = clampEnd.getTime() - clampStart.getTime() + 86_400_000;
    const leftPct = (leftMs / totalMs) * 100;
    const widthPct = (widthMs / totalMs) * 100;

    const isTodayWeek = today >= clampStart && today <= clampEnd;

    allWeeks.push({
      label: `Н${weekNum}`,
      leftPct,
      widthPct,
      isTodayWeek,
    });

    d.setDate(d.getDate() + 7);
    weekNum++;
    if (weekNum > 16) break; // safety
  }

  // Group weeks by dominant month
  const monthMap = new Map<string, WeekEntry[]>();
  for (const w of allWeeks) {
    // Find midpoint of week
    const midPct = w.leftPct + w.widthPct / 2;
    const midMs = (midPct / 100) * totalMs;
    const midDate = new Date(start.getTime() + midMs);
    const monthKey = `${midDate.getFullYear()}-${midDate.getMonth()}`;
    if (!monthMap.has(monthKey)) monthMap.set(monthKey, []);
    monthMap.get(monthKey)!.push(w);
  }

  return Array.from(monthMap.entries()).map(([key, weeks]) => {
    const [, monthIdx] = key.split('-').map(Number);
    return { label: RU_MONTHS_SHORT[monthIdx] ?? '', weeks };
  });
}

function dateToBarPct(dateStr: string | null, start: Date, totalMs: number): number {
  if (!dateStr) return 0;
  const d = new Date(dateStr + 'T00:00:00');
  return Math.max(0, Math.min(100, ((d.getTime() - start.getTime()) / totalMs) * 100));
}

export default function PlaneGantt({
  assignments,
  employees,
  employeeLoad,
  quarter,
  year,
  planLabel,
  onAssignmentClick,
}: Props) {
  const [filters, setFilters] = useState<PlaneFilters>({
    projects: [],
    employees: [],
    roles: [],
    status: [],
  });
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() => {
    return localStorage.getItem('rp_plane_sidebar_collapsed') === '1';
  });

  const toggleSidebar = () => {
    setSidebarCollapsed(prev => {
      const next = !prev;
      localStorage.setItem('rp_plane_sidebar_collapsed', next ? '1' : '0');
      return next;
    });
  };

  const { start: qStart, end: qEnd } = useMemo(() => quarterBounds(quarter, year), [quarter, year]);
  const totalMs = qEnd.getTime() - qStart.getTime() + 86_400_000;

  const monthGroups = useMemo(() => buildWeekGroups(qStart, qEnd), [qStart, qEnd]);

  // Derive project list from assignments
  const projects = useMemo(() => {
    const counts = new Map<string, number>();
    for (const a of assignments) {
      const key = a.backlog_item_key?.split('-')[0] ?? 'N/A';
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
    return Array.from(counts.entries())
      .map(([key, count]) => ({ key, count }))
      .sort((a, b) => b.count - a.count);
  }, [assignments]);

  // Employees who have at least one assignment in quarter
  const activeEmployeeIds = useMemo(() => {
    const ids = new Set<string>();
    for (const a of assignments) {
      if (a.employee_id) ids.add(a.employee_id);
    }
    return ids;
  }, [assignments]);

  // Build overload set from employeeLoad
  const overloadedIds = useMemo(() => {
    const ids = new Set<string>();
    if (!employeeLoad) return ids;
    for (const row of employeeLoad) {
      const hasOverload = row.days.some(d => d.pct > 1.1);
      if (hasOverload) ids.add(row.employee_id);
    }
    return ids;
  }, [employeeLoad]);

  // Filter assignments
  const filteredAssignments = useMemo(() => {
    let list = assignments;

    if (filters.projects.length > 0) {
      list = list.filter(a => {
        const key = a.backlog_item_key?.split('-')[0] ?? 'N/A';
        return filters.projects.includes(key);
      });
    }
    if (filters.roles.length > 0) {
      list = list.filter(a => filters.roles.includes(PHASE_ROLE_MAP[a.phase] ?? a.phase));
    }
    if (filters.employees.length > 0) {
      list = list.filter(a => a.employee_id && filters.employees.includes(a.employee_id));
    }

    return list;
  }, [assignments, filters.projects, filters.roles, filters.employees]);

  // Build tree: Project → Initiative → Phase
  type PhaseGroup = { phase: 'analyst' | 'dev' | 'qa' | 'opo'; assignments: AssignmentOut[]; totalHours: number };
  type InitiativeNode = {
    id: string;
    key: string | null;
    title: string;
    projectKey: string;
    priority: number | null;
    queuePosition: number | null;
    phases: PhaseGroup[];
    totalHours: number;
    overload: boolean;
  };
  type ProjectNode = {
    key: string;
    initiatives: InitiativeNode[];
    totalHours: number;
  };

  const tree = useMemo<ProjectNode[]>(() => {
    const projMap = new Map<string, Map<string, { sample: AssignmentOut; phases: Map<string, AssignmentOut[]> }>>();
    for (const a of filteredAssignments) {
      if (!a.start_date || !a.end_date) continue;
      const projKey = a.backlog_item_key?.split('-')[0] ?? 'N/A';
      let proj = projMap.get(projKey);
      if (!proj) { proj = new Map(); projMap.set(projKey, proj); }
      let init = proj.get(a.backlog_item_id);
      if (!init) {
        init = { sample: a, phases: new Map() };
        proj.set(a.backlog_item_id, init);
      }
      let bars = init.phases.get(a.phase);
      if (!bars) { bars = []; init.phases.set(a.phase, bars); }
      bars.push(a);
    }
    const phaseOrder: Array<'analyst' | 'dev' | 'qa' | 'opo'> = ['analyst', 'dev', 'qa', 'opo'];
    const projects: ProjectNode[] = Array.from(projMap.entries()).map(([projKey, initMap]) => {
      const initiatives: InitiativeNode[] = Array.from(initMap.entries()).map(([id, { sample, phases }]) => {
        const phaseGroups: PhaseGroup[] = phaseOrder
          .filter(p => phases.has(p))
          .map(p => {
            const bars = phases.get(p)!;
            const hrs = bars.reduce((s, a) => s + (a.hours_allocated ?? 0), 0);
            return { phase: p, assignments: bars, totalHours: hrs };
          });
        const totalHrs = phaseGroups.reduce((s, g) => s + g.totalHours, 0);
        const hasOverload = phaseGroups.some(g => g.assignments.some(a => a.employee_id && overloadedIds.has(a.employee_id)));
        return {
          id,
          key: sample.backlog_item_key,
          title: sample.backlog_item_title,
          projectKey: projKey,
          priority: sample.priority ?? null,
          queuePosition: sample.queue_position ?? null,
          phases: phaseGroups,
          totalHours: totalHrs,
          overload: hasOverload,
        };
      });
      initiatives.sort((a, b) =>
        (a.queuePosition ?? Infinity) - (b.queuePosition ?? Infinity)
        || (a.priority ?? Infinity) - (b.priority ?? Infinity) || a.title.localeCompare(b.title, 'ru')
      );
      const projTotal = initiatives.reduce((s, i) => s + i.totalHours, 0);
      return { key: projKey, initiatives, totalHours: projTotal };
    });
    projects.sort((a, b) => b.totalHours - a.totalHours);
    return projects;
  }, [filteredAssignments, overloadedIds]);

  // Collapse state
  type CollapseState = { projects: Set<string>; initiatives: Set<string> };
  const [collapsed, setCollapsed] = useState<CollapseState>(() => {
    try {
      const raw = localStorage.getItem('rp_plane_collapse');
      if (raw) {
        const obj = JSON.parse(raw);
        return {
          projects: new Set<string>(obj.projects ?? []),
          initiatives: new Set<string>(obj.initiatives ?? []),
        };
      }
    } catch { /* ignore */ }
    return { projects: new Set(), initiatives: new Set() };
  });

  const persistCollapse = (next: CollapseState) => {
    localStorage.setItem('rp_plane_collapse', JSON.stringify({
      projects: Array.from(next.projects),
      initiatives: Array.from(next.initiatives),
    }));
    setCollapsed(next);
  };

  const toggleProject = (key: string) => {
    const projects = new Set(collapsed.projects);
    if (projects.has(key)) projects.delete(key); else projects.add(key);
    persistCollapse({ projects, initiatives: collapsed.initiatives });
  };

  const toggleInitiative = (id: string) => {
    const initiatives = new Set(collapsed.initiatives);
    if (initiatives.has(id)) initiatives.delete(id); else initiatives.add(id);
    persistCollapse({ projects: collapsed.projects, initiatives });
  };

  const expandAll = () => persistCollapse({ projects: new Set(), initiatives: new Set() });
  const collapseAll = () => {
    const projects = new Set(tree.map(p => p.key));
    const initiatives = new Set(tree.flatMap(p => p.initiatives.map(i => i.id)));
    persistCollapse({ projects, initiatives });
  };

  // Today line position
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const todayPct = dateToBarPct(today.toISOString().slice(0, 10), qStart, totalMs);
  const showTodayLine = today >= qStart && today <= qEnd;

  // Period chip
  const qStartFmt = `${qStart.getDate()} ${RU_MONTHS_SHORT[qStart.getMonth()]}`;
  const qEndFmt = `${qEnd.getDate()} ${RU_MONTHS_SHORT[qEnd.getMonth()]} ${year}`;

  return (
    <div className={css.shell}>
      {/* Header */}
      <div className={css.header}>
        <div className={css.breadcrumb}>
          <span>Планирование</span>
          <span>{quarter} {year}</span>
          {planLabel && <span>{planLabel}</span>}
        </div>
        <div style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center' }}>
          <span className={css.periodChip}>{qStartFmt} — {qEndFmt}</span>
        </div>
      </div>

      {/* Body */}
      <div className={`${css.body}${sidebarCollapsed ? ` ${css.sidebarCollapsed}` : ''}`}>
        <PlaneSidebar
          employees={employees.filter(e => activeEmployeeIds.has(e.id))}
          projects={projects}
          filters={filters}
          quarter={quarter}
          year={year}
          onChange={setFilters}
        />

        <div className={css.main}>
          {/* Toolbar */}
          <div className={css.toolbar}>
            <button
              type="button"
              className={css.collapseBtn}
              onClick={toggleSidebar}
              title={sidebarCollapsed ? 'Показать фильтры' : 'Скрыть фильтры'}
              aria-label={sidebarCollapsed ? 'Показать фильтры' : 'Скрыть фильтры'}
            >
              {sidebarCollapsed ? '☰' : '✕'}
            </button>
            <button
              type="button"
              className={css.todayBtn}
              onClick={() => {
                const el = document.getElementById('plane-today-line');
                el?.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
              }}
            >
              Сегодня
            </button>

            {/* Phase legend */}
            <div className={css.phaseLegend}>
              {(['analyst', 'dev', 'qa', 'opo'] as const).map(p => (
                <span key={p} className={`${css.legendChip} ${css[`legend_${p}`]}`} title={PHASE_META[p].label}>
                  <span className={css.legendDot} />
                  {PHASE_META[p].letter} · {PHASE_META[p].label}
                </span>
              ))}
            </div>

            <span className={css.toolbarSpacer} />
            <button type="button" className={css.zoomBtn} title="Увеличить масштаб">+</button>
            <button type="button" className={css.zoomBtn} title="Уменьшить масштаб">−</button>
          </div>

          {/* Grid */}
          <div className={css.gridWrapper}>
            {/* Grid header */}
            <div className={css.gridHeader}>
              <div className={css.leftColHeader}>
                <span>Проект / Инициатива / Фаза</span>
                <span className={css.headerActions}>
                  <button type="button" className={css.miniLink} onClick={expandAll} title="Развернуть всё">▼</button>
                  <button type="button" className={css.miniLink} onClick={collapseAll} title="Свернуть всё">▶</button>
                </span>
              </div>
              <div className={css.weekColumns}>
                {monthGroups.map(mg => (
                  <div key={mg.label} className={css.monthGroup}>
                    <div className={css.monthLabel}>{mg.label}</div>
                    <div className={css.weekCells}>
                      {mg.weeks.map(w => (
                        <div
                          key={w.label}
                          className={`${css.weekCell}${w.isTodayWeek ? ` ${css.today}` : ''}`}
                        >
                          {w.label}
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            {/* Rows */}
            <div className={css.rows}>
              {showTodayLine && (
                <div
                  id="plane-today-line"
                  className={css.todayLine}
                  style={{ left: `calc(240px + ${todayPct}%)` }}
                >
                  <div className={css.todayDot} />
                </div>
              )}

              {tree.length === 0 && (
                <div className={css.emptyState}>
                  <span className={css.emptyIcon}>📋</span>
                  <span>Нет назначений для отображения</span>
                  {(filters.employees.length > 0 || filters.projects.length > 0 || filters.roles.length > 0) && (
                    <button
                      type="button"
                      className={css.resetLink}
                      onClick={() => setFilters({ projects: [], employees: [], roles: [], status: [] })}
                    >
                      Сбросить фильтры
                    </button>
                  )}
                </div>
              )}

              {tree.map(proj => {
                const projCollapsed = collapsed.projects.has(proj.key);
                return (
                  <div key={`proj-${proj.key}`}>
                    {/* Project group header */}
                    <div className={css.projectRow} onClick={() => toggleProject(proj.key)}>
                      <div className={css.leftCol}>
                        <span className={`${css.caret}${projCollapsed ? '' : ` ${css.open}`}`}>▶</span>
                        <span
                          className={css.projectChip}
                          style={{ background: avatarColor(proj.key) }}
                        >
                          {proj.key}
                        </span>
                        <span className={css.projectMeta}>
                          {proj.initiatives.length} {plural(proj.initiatives.length, 'инициатива', 'инициативы', 'инициатив')}
                        </span>
                        <span className={css.projectHours}>{proj.totalHours.toFixed(0)} ч</span>
                      </div>
                      <div className={css.projectTrack} />
                    </div>

                    {/* Initiatives */}
                    {!projCollapsed && proj.initiatives.map(init => {
                      const initCollapsed = collapsed.initiatives.has(init.id);
                      return (
                        <div key={`init-${init.id}`}>
                          {/* Initiative header */}
                          <div
                            className={`${css.initiativeRow}${init.overload ? ` ${css.overload}` : ''}`}
                            onClick={() => toggleInitiative(init.id)}
                          >
                            <div className={css.leftCol}>
                              <span className={css.indent1} />
                              <span className={`${css.caret}${initCollapsed ? '' : ` ${css.open}`}`}>▶</span>
                              {init.key && <span className={css.itemKey}>{init.key}</span>}
                              <span className={css.itemTitle} title={init.title}>{init.title}</span>
                              {init.priority != null && (
                                <span className={css.priorityChip}>P{init.priority}</span>
                              )}
                              {init.overload && (
                                <span className={css.overloadIcon} title="Есть перегрузка">▲</span>
                              )}
                              <span className={css.itemHours}>{init.totalHours.toFixed(0)} ч</span>
                            </div>
                            <div className={css.summaryTrack}>
                              {init.phases.map(g => {
                                if (g.assignments.length === 0) return null;
                                const startMin = Math.min(...g.assignments.map(a => new Date(a.start_date! + 'T00:00:00').getTime()));
                                const endMax = Math.max(...g.assignments.map(a => new Date(a.end_date! + 'T00:00:00').getTime()));
                                const leftPct = Math.max(0, ((startMin - qStart.getTime()) / totalMs) * 100);
                                const widthPct = Math.max(0.4, ((endMax - startMin) / totalMs) * 100);
                                return (
                                  <div
                                    key={g.phase}
                                    className={`${css.summaryBar} ${css[g.phase]}`}
                                    style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                                  />
                                );
                              })}
                            </div>
                          </div>

                          {/* Phase rows */}
                          {!initCollapsed && init.phases.map(g => (
                            <div
                              key={`ph-${init.id}-${g.phase}`}
                              className={css.phaseRow}
                            >
                              <div className={css.leftCol}>
                                <span className={css.indent2} />
                                <span className={`${css.phaseLetterChip} ${css[`phaseLetterChip_${g.phase}`]}`}>
                                  {PHASE_META[g.phase].letter}
                                </span>
                                <span className={css.phaseName}>{PHASE_META[g.phase].label}</span>
                                <span className={css.phaseHours}>{g.totalHours.toFixed(0)} ч</span>
                              </div>
                              <div className={css.barTrack}>
                                {g.assignments.map(a => {
                                  const leftPct = dateToBarPct(a.start_date, qStart, totalMs);
                                  const endPct = dateToBarPct(a.end_date, qStart, totalMs);
                                  const widthPct = Math.max(endPct - leftPct, 0.5);
                                  const empName = a.employee_name ?? a.scenario_assignee_name ?? '—';
                                  const empInitials = initials(empName);
                                  const isOverEmp = a.employee_id ? overloadedIds.has(a.employee_id) : false;
                                  const hrs = a.hours_allocated?.toFixed(0) ?? '?';
                                  return (
                                    <div
                                      key={a.id}
                                      className={`${css.bar} ${css[g.phase]}${isOverEmp ? ` ${css.barOverload}` : ''}`}
                                      style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                                      title={`${empName} — ${PHASE_META[g.phase].label} — ${hrs} ч${isOverEmp ? ' · перегрузка' : ''}`}
                                      onClick={() => onAssignmentClick(a.id)}
                                    >
                                      <span
                                        className={css.barInitials}
                                        style={{ background: avatarColor(empName) }}
                                      >
                                        {empInitials}
                                      </span>
                                      <span className={css.barTitle}>{empName}</span>
                                      <span className={css.barHours}>{hrs}ч</span>
                                    </div>
                                  );
                                })}
                              </div>
                            </div>
                          ))}
                        </div>
                      );
                    })}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
