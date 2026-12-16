import { Fragment, useMemo } from 'react';
import { DndContext, closestCenter } from '@dnd-kit/core';
import { SortableContext, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { restrictToVerticalAxis } from '@dnd-kit/modifiers';
import BacklogAllocRow, { AllocationPeople } from './BacklogAllocRow';
import SubgroupSectionHeader from './SubgroupSectionHeader';
import ProjectGroupRow from './ProjectGroupRow';
import { ResultButton } from './QuarterResults';
import { DARK_THEME } from '../../utils/constants';
import { Link } from 'react-router';
import { ArrowRightOutlined } from '@ant-design/icons';
import { useGlobalPeriod } from '../../hooks/useGlobalPeriod';
import { useEmployees } from '../../hooks/useCapacity';
import { customerOptions } from '../../utils/customerOptions';
import { useTeamEstimate } from '../TeamEstimate';
import type { AllocationResponse } from '../../types/api';
import type { PlanningPageState } from '../../pages/PlanningPage';

/**
 * Строки бэклога сценария секциями групп с перетаскиванием — общие для
 * раскладки Aurora и раскладок обложек.
 */
export default function BacklogSections({ p }: { p: PlanningPageState }) {
  const {
    scenarioId,
    compact,
    flashingIds,
    roles,
    jiraBaseUrl,
    scenario,
    opoOff,
    allocations,
    allocLoading,
    continuation,
    personSort,
    handleDragEnd,
    resourceSummary,
    teamAssigneeOptions,
    isDraft,
    rowStateClass,
    toggleAllocation,
    registerRowRef,
    handlePriorityChange,
    handlePersonChange,
    hasSubgroups,
    subgroupOptions,
    missingStages,
    shownSections,
    collapsedSections,
    toggleSection,
    handleSubgroupChange,
    handleOpenBreakdown,
    gridTemplate,
    gridGap,
  } = p;
  const { period, setPeriod } = useGlobalPeriod();
  const employees = useEmployees();
  const customers = useMemo(() => customerOptions(employees.data ?? [], allocations), [employees.data, allocations]);
  const team = scenario?.team ?? '';
  const quarter = Number(scenario?.quarter?.slice(1));
  // Оценка проекта командой на квартал сценария — тот же редактор, что в «Целевых задачах».
  const estimate = useTeamEstimate(team, !!scenarioId && !!scenario?.year && quarter > 0, opoOff,
    scenarioId && scenario?.year ? { year: scenario.year, quarter, scenario: scenarioId } : undefined);
  // В строке проекта: оценка команды и переход к его эпикам в «Целевых задачах».
  function projectAction(a: AllocationResponse) {
    if (!a.project_priority || !a.jira_key) return undefined;
    const row = { jira_key: a.jira_key, title: a.title, project_priorities: { [team]: null } };
    const result = p.quarterResults.data?.[a.id];
    return <>
      {estimate.button(row)}
      <Link to={'/backlog?view=active&q=' + encodeURIComponent(a.jira_key)}
        title="Открыть проект и его этапы в целевых задачах"
        onClick={ev => {
          ev.stopPropagation();
          if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
          if (scenario?.year && quarter && (period.year !== scenario.year || period.quarter !== quarter)) {
            void setPeriod({ year: scenario.year, quarter });
          }
        }}>Целевые задачи <ArrowRightOutlined /></Link>
      {a.included && scenarioId &&
        <ResultButton key={scenarioId + a.id + isDraft} scenarioId={scenarioId} allocId={a.id}
          row={result} draft={isDraft} team={team} error={p.quarterResults.error} />}
    </>;
  }
  return (
  <DndContext
    collisionDetection={closestCenter}
    modifiers={[restrictToVerticalAxis]}
    onDragEnd={handleDragEnd}
  >
    <div>
    {estimate.switchDraft(p.setScenarioId)}
    {shownSections.map((section) => {
      const visible = section.rows.flatMap(group => group.project ? [] : group.items);
      const collapsed = section.id !== null && collapsedSections.has(section.id);
      return (
        <div key={section.id ?? '__all__'}>
          {section.id !== null && (
            <SubgroupSectionHeader
              name={section.name}
              items={section.items}
              rowCount={section.rows.length}
              includedCount={section.rows.filter(r => r.included).length}
              collapsed={collapsed}
              roles={roles}
              opoOff={opoOff}
              onToggle={() => toggleSection(section.id!)}
            />
          )}
          {!collapsed && (
            <SortableContext
              items={visible.map((a) => a.id)}
              strategy={verticalListSortingStrategy}
            >
              <div>
                {section.rows.map(group => (
                  <Fragment key={group.key}>
                  {group.project && <ProjectGroupRow projectKey={group.project.key} title={group.project.title}
                    subgroupName={hasSubgroups ? section.name : undefined}
                    people={isDraft && group.items.length === 1 ? (
                      <AllocationPeople alloc={group.items[0]} scenarioId={scenarioId!} isDraft roles={roles}
                        legacyKey={group.project.key} subgroupName={hasSubgroups ? section.name : undefined}
                        teamAssigneeOptions={teamAssigneeOptions} customerOptions={customers} onPersonChange={handlePersonChange} />
                    ) : undefined}
                    onRemove={isDraft && group.included ? () => toggleAllocation(group.items.find(a => a.included)!) : undefined}
                    items={group.items} roles={roles} opoOff={opoOff} gridTemplate={gridTemplate} gridGap={gridGap} />}
                  {!group.project && group.items.map((a) => (
                  <BacklogAllocRow
                    key={a.id}
                    alloc={a}
                    scenarioId={scenarioId!}
                    scenarioStatus={(scenario?.status ?? 'draft') as 'draft' | 'approved'}
                    isDraft={isDraft}
                    noStages={!!a.jira_key && missingStages.has(a.jira_key)}
                    dragLocked={personSort !== null}
                    compact={compact}
                    flashing={flashingIds.has(a.id)}
                    rowStateClass={rowStateClass(a)}
                    gridTemplate={gridTemplate}
                    gridGap={gridGap}
                    continuationInfo={continuation?.info_by_allocation_id?.[a.id]}
                    teamAssigneeOptions={teamAssigneeOptions}
                    customerOptions={customers}
                    subgroupOptions={hasSubgroups ? subgroupOptions : undefined}
                    roles={roles}
                    opoOff={opoOff}
                    jiraBaseUrl={jiraBaseUrl}
                    resourceTotalForBacklog={resourceSummary?.available_for_backlog_total ?? 0}
                    registerRef={registerRowRef}
                    onToggle={toggleAllocation}
                    onPriorityChange={handlePriorityChange}
                    onPersonChange={handlePersonChange}
                    onSubgroupChange={handleSubgroupChange}
                    onOpenBreakdown={handleOpenBreakdown}
                    projectAction={projectAction(a)}
                  />
                  ))}
                  </Fragment>
                ))}
              </div>
            </SortableContext>
          )}
        </div>
      );
    })}
    {estimate.header}
    {(allocations ?? []).length === 0 && !allocLoading && (
      <div style={{ padding: 24, textAlign: 'center', color: DARK_THEME.textMuted, fontSize: 13 }}>
        В сценарии нет элементов. Добавьте задачи в бэклог — они появятся автоматически.
      </div>
    )}
    </div>
  </DndContext>
  );
}
