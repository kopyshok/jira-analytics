import { Fragment, memo, useCallback, useMemo, useState, type ReactNode } from 'react';
import { DndContext, closestCenter } from '@dnd-kit/core';
import { SortableContext, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { restrictToVerticalAxis } from '@dnd-kit/modifiers';
import BacklogAllocRow, { AllocationPeople, type BacklogAllocRowProps } from './BacklogAllocRow';
import SubgroupSectionHeader from './SubgroupSectionHeader';
import ProjectGroupRow from './ProjectGroupRow';
import CategoriesLink from './CategoriesLink';
import { ResultButton } from './QuarterResultsLazy';
import { DARK_THEME } from '../../utils/constants';
import { Link } from 'react-router';
import { ArrowRightOutlined } from '@ant-design/icons';
import { useGlobalPeriod } from '../../hooks/useGlobalPeriod';
import { useEmployees } from '../../hooks/useCapacity';
import { customerOptions } from '../../utils/customerOptions';
import { useTeamEstimate } from '../TeamEstimate';
import { ProjectGroups } from '../ProjectGroups';
import { groupNames, hasGroupSplit, projectGroupIds, SHARED } from '../../utils/projectGroups';
import type { AllocationResponse, QuarterResult } from '../../types/api';
import type { PlanningPageState } from '../../pages/PlanningPage';

// Смена ссылки на список в SortableContext перерисовывает каждую строку.
function useStableList(values: string[]) {
  const [previous, setPrevious] = useState(values);
  if (previous.length === values.length && previous.every((v, i) => v === values[i])) return previous;
  setPrevious(values);
  return values;
}

function SortableRows({ ids, children }: { ids: string[]; children: ReactNode }) {
  const items = useStableList(ids);
  return <SortableContext items={items} strategy={verticalListSortingStrategy}>{children}</SortableContext>;
}

type ScenarioRowProps = BacklogAllocRowProps & {
  result?: QuarterResult;
  renderAction: (item: AllocationResponse, result?: QuarterResult) => ReactNode;
};

const ScenarioRow = memo(function ScenarioRow({ result, renderAction, ...props }: ScenarioRowProps) {
  return <BacklogAllocRow {...props} projectAction={renderAction(props.alloc, result)}
    keyAction={props.alloc.jira_key ? <CategoriesLink issueKey={props.alloc.jira_key} /> : undefined} />;
});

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
    sort,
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
    financeColumns,
  } = p;
  const { period, setPeriod } = useGlobalPeriod();
  const employees = useEmployees();
  // Галочки и перетаскивание не меняют список заказчиков для всех строк.
  const customerNames = useStableList([...new Set(allocations?.flatMap(a => a.customer ? [a.customer] : []))].sort());
  const customers = useMemo(() => customerOptions(employees.data ?? [],
    customerNames.map(customer => ({ customer }))), [employees.data, customerNames]);
  const team = scenario?.team ?? '';
  const quarter = Number(scenario?.quarter?.slice(1));
  const year = scenario?.year;
  const renderGroups = useCallback((a: AllocationResponse) =>
    a.jira_key && year && quarter
      ? <ProjectGroups key={scenarioId} projectKey={a.jira_key} ids={projectGroupIds(a)}
          hours={hasGroupSplit(a) ? a.subgroup_hours : undefined}
          team={team} year={year} quarter={quarter} options={subgroupOptions} editable={isDraft} />
      : undefined, [scenarioId, team, year, quarter, subgroupOptions, isDraft]);
  // Оценка проекта командой на квартал сценария — тот же редактор, что в «Целевых задачах».
  const estimate = useTeamEstimate(team, !!scenarioId && !!scenario?.year && quarter > 0, opoOff,
    scenarioId && scenario?.year ? { year: scenario.year, quarter, scenario: scenarioId } : undefined, subgroupOptions);
  // В строке проекта: оценка команды и переход к его эпикам в «Целевых задачах».
  const estimateButton = estimate.button;
  const resultError = p.quarterResults.error;
  const resultsOn = p.resultsOn;
  const projectAction = useCallback((a: AllocationResponse, result?: QuarterResult) => {
    if (!a.project_priority || !a.jira_key) return undefined;
    const row = { jira_key: a.jira_key, title: a.title, project_priorities: { [team]: null },
      subgroup_ids: a.subgroup_ids, subgroup_id: a.subgroup_id, subgroup_hours: a.subgroup_hours };
    return <>
      {estimateButton(row)}
      <Link to={'/backlog?view=active&q=' + encodeURIComponent(a.jira_key)}
        title="Открыть проект и его этапы в целевых задачах"
        onClick={ev => {
          ev.stopPropagation();
          if (ev.ctrlKey || ev.metaKey || ev.altKey || ev.shiftKey) return;
          if (year && quarter && (period.year !== year || period.quarter !== quarter)) {
            void setPeriod({ year, quarter });
          }
        }}>Целевые задачи <ArrowRightOutlined /></Link>
      {resultsOn && a.included && scenarioId &&
        <ResultButton key={scenarioId + a.id + isDraft} scenarioId={scenarioId} allocId={a.id}
          row={result} draft={isDraft} team={team} error={resultError} />}
    </>;
  }, [team, estimateButton, period, setPeriod, year, quarter, scenarioId, isDraft, resultError, resultsOn]);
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
            <SortableRows ids={visible.map(a => a.id)}>
              <div>
                {section.rows.map(group => (
                  <Fragment key={group.key}>
                  {group.project && <ProjectGroupRow projectKey={group.project.key} title={group.project.title}
                    keyAction={<CategoriesLink issueKey={group.project.key} />}
                    subgroupName={section.id === SHARED
                      ? groupNames([...new Set(group.items.flatMap(projectGroupIds))], subgroupOptions)
                      : hasSubgroups ? section.name : undefined}
                    people={isDraft && group.items.length === 1 ? (
                      <AllocationPeople alloc={group.items[0]} scenarioId={scenarioId!} isDraft roles={roles}
                        legacyKey={group.project.key} subgroupName={hasSubgroups ? section.name : undefined}
                        teamAssigneeOptions={teamAssigneeOptions} customerOptions={customers} onPersonChange={handlePersonChange} />
                    ) : undefined}
                    onRemove={isDraft && group.included ? () => toggleAllocation(group.items.find(a => a.included)!, true) : undefined}
                    items={group.items} roles={roles} opoOff={opoOff} gridTemplate={gridTemplate} gridGap={gridGap} />}
                  {!group.project && group.items.map((a) => (
                  <ScenarioRow
                    key={a.id}
                    alloc={a}
                    scenarioId={scenarioId!}
                    scenarioStatus={(scenario?.status ?? 'draft') as 'draft' | 'approved'}
                    isDraft={isDraft}
                    noStages={!!a.jira_key && missingStages.has(a.jira_key)}
                    dragLocked={sort !== null}
                    compact={compact}
                    flashing={flashingIds.has(a.id)}
                    rowStateClass={rowStateClass(a)}
                    gridTemplate={gridTemplate}
                    gridGap={gridGap}
                    continuationInfo={continuation?.info_by_allocation_id?.[a.id]}
                    teamAssigneeOptions={teamAssigneeOptions}
                    customerOptions={customers}
                    subgroupOptions={hasSubgroups ? subgroupOptions : undefined}
                    projectGroups={hasSubgroups ? renderGroups : undefined}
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
                    result={p.quarterResults.data?.[a.id]}
                    renderAction={projectAction}
                    financeColumns={financeColumns}
                  />
                  ))}
                  </Fragment>
                ))}
              </div>
            </SortableRows>
          )}
        </div>
      );
    })}
    {estimate.header}
    {p.groupNotice && !shownSections.length && !allocLoading && !!allocations?.length && (
      <div style={{ padding: 24, textAlign: 'center', color: DARK_THEME.textMuted }}>У выбранных групп нет работ в списке.</div>
    )}
    {(allocations ?? []).length === 0 && !allocLoading && (
      <div style={{ padding: 24, textAlign: 'center', color: DARK_THEME.textMuted, fontSize: 13 }}>
        В сценарии нет элементов. Добавьте задачи в бэклог — они появятся автоматически.
      </div>
    )}
    </div>
  </DndContext>
  );
}
