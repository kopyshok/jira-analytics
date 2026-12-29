import { lazy, Suspense, type ComponentProps } from 'react';
import type { PlanningPageState } from '../../pages/PlanningPage';

// Показ результатов квартала выключен по умолчанию: код окна и кнопки
// приезжает на страницу, только когда его включили в настройках.
const load = () => import('./QuarterResults');
const Results = lazy(() => load().then(m => ({ default: m.ScenarioResults })));
const Button = lazy(() => load().then(m => ({ default: m.ResultButton })));

export const ScenarioResults = ({ p }: { p: PlanningPageState }) =>
  p.resultsOn ? <Suspense fallback={null}><Results p={p} /></Suspense> : null;

export const ResultButton = (props: ComponentProps<typeof Button>) =>
  <Suspense fallback={null}><Button {...props} /></Suspense>;
