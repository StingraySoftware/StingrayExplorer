import { act, renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { archiveSearchFields as fields } from '@/api/workbenchFields';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import metadata from '@/test/missionFileMetadata.json';
import { useArchiveRegion } from './archiveRegion';

it('retains the unsent RXTE region query across tab unmount and project restore', () => {
  const rxte = metadata.rxte;
  const radiusKey = 'DataIngestion/HeasarcBrowserPanel.tsx:searchRadius:6';
  restoreWorkspaceSession({ version: 1, fields: {
    [fields.selectedMission]: 'RXTE', [fields.sourceName]: 'M82_ULX',
    [fields.startDate]: '2009-12-18', [fields.minExposure]: String(rxte.total_gti_time),
    [radiusKey]: 0.125,
  } });
  const first = renderHook(useArchiveRegion);
  expect(first.result.current.params).toEqual({
    radius: 0.125, max_results: 100, start_date: '2009-12-18', min_exposure: rxte.total_gti_time,
  });
  const revision = getWorkspaceChanges().revision;
  act(() => first.result.current.setMaxResults('395'));
  expect(getWorkspaceChanges().revision).toBeGreaterThan(revision);
  first.unmount();
  const next = renderHook(useArchiveRegion);
  expect(next.result.current.params?.max_results).toBe(395);
  act(() => next.result.current.setRadius('0.005'));
  const saved = workspaceSession();
  expect(saved.fields[radiusKey]).toBe(0.005);
  expect(saved.fields[fields.maxResults]).toBe(395);
  act(() => restoreWorkspaceSession());
  expect(next.result.current.params).toEqual({ radius: 0.5, max_results: 100 });
  act(() => restoreWorkspaceSession(saved));
  expect(next.result.current.params).toEqual({
    radius: 0.005, max_results: 395, start_date: '2009-12-18', min_exposure: rxte.total_gti_time,
  });
  next.unmount();
});

it('refuses incomplete or out-of-range edits without silently changing the query', () => {
  restoreWorkspaceSession({ version: 1, fields: {
    [fields.selectedMission]: 'RXTE', [fields.sourceName]: 'M82_ULX',
    [fields.startDate]: '2009-12-18',
  } });
  const { result, unmount } = renderHook(useArchiveRegion);
  for (const limit of ['', '0', '34.49', String(metadata.rxte.total_events)]) {
    act(() => result.current.setMaxResults(limit));
    expect(result.current.params).toBeNull();
    expect(result.current.maxResults).toBe(limit === '' ? '' : Number(limit));
    expect(result.current.error).toMatch(/whole number/);
  }
  act(() => result.current.setMaxResults(String(metadata.crab.total_events)));
  for (const radius of ['0', '10.1', '']) {
    act(() => result.current.setRadius(radius));
    expect(result.current.params).toBeNull();
    expect(result.current.error).toMatch(/radius/);
  }
  const saved = workspaceSession();
  act(() => restoreWorkspaceSession());
  act(() => restoreWorkspaceSession(saved));
  expect(result.current.radius).toBe('');
  act(() => result.current.setRadius('10'));
  expect(result.current.params?.max_results).toBe(1000);
  act(() => result.current.setMinExposure('-1'));
  expect(result.current.error).toMatch(/exposure/);
  act(() => result.current.setMinExposure(''));
  act(() => result.current.setEndDate('2009-12-17'));
  expect(result.current.error).toMatch(/start date/);
  act(() => result.current.setEndDate('2009-12-18'));
  expect(result.current.error).toBeNull();
  unmount();
});
