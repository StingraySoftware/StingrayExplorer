import { afterEach, expect, it } from 'vitest';
import { beginWorkspaceRequest, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { setWorkspaceFields, restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { captureDashboardDraft } from './index';
import { panelTrace } from './Report';

afterEach(() => {
  restoreWorkspaceSession();
  resetWorkspaceChanges();
});

it('accepts a configuration after its own tracked request but protects newer drafts and projects', () => {
  setWorkspaceFields({ 'QuickLook/Dashboard:dt': '0.125', 'QuickLook/Dashboard:panels': ['lightcurve'] });
  const unchanged = captureDashboardDraft();
  const finish = beginWorkspaceRequest();
  finish();
  expect(unchanged()).toBe(true);
  setWorkspaceFields({ 'QuickLook/Dashboard:dt': '0.' });
  expect(unchanged()).toBe(false);
  const sameText = captureDashboardDraft();
  restoreWorkspaceSession(workspaceSession());
  expect(sameText()).toBe(false);
});

it('breaks traces at gaps without inserting zeros or changing the report', () => {
  const values = { result_id: 'a', time: [0.5, 1.5, 4.5, 5.5], counts: [3, 5, 6, 8], dt: 1, warnings: [] };
  const trace = panelTrace(values);
  expect(trace).toMatchObject({ x: [0.5, 1.5, 2.5, 4.5, 5.5], y: [3, 5, null, 6, 8], connectgaps: false });
  expect(values.counts).toEqual([3, 5, 6, 8]);
  expect(values.time).toEqual([0.5, 1.5, 4.5, 5.5]);
});
