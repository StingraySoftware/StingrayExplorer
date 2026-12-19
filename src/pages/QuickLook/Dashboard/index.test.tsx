import { afterEach, expect, it } from 'vitest';
import { beginWorkspaceRequest, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { setWorkspaceFields, restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { captureDashboardDraft } from './index';
import Report, { panelTrace } from './Report';
import { render, screen } from '@testing-library/react';
import type { DashboardReport } from '@/api/dashboardApi';
import capture from '@/test/rxteDashboard.json';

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
  const values = structuredClone(capture.gap);
  const original = structuredClone(values);
  const trace = panelTrace(values);
  expect(trace).toMatchObject({ x: [10.25, 10.75, 11.25, 11.75, 12.25, 14.25, 14.75, 15.25, 15.75], y: [9, 4, 6, 2, null, 2, 4, 5, 7], connectgaps: false });
  expect(values).toEqual(original);
});

it('renders successful measured panels even if earlier metadata has no units', () => {
  const report = structuredClone(capture.report) as unknown as DashboardReport;
  delete report.observations[0].panels!.power!.data!.metadata!.units;
  render(<Report report={report} />);
  expect(screen.getByRole('region', { name: 'Dashboard report' })).toBeVisible();
  expect(screen.getByRole('heading', { name: 'Power spectrum' })).toBeVisible();
});
