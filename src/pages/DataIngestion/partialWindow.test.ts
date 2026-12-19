import { act, renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import metadata from '@/test/missionFileMetadata.json';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { partialInput, partialWindowError, usePartialInput, type PartialWindow } from './partialWindow';

it('keeps entered row selections and rejects invalid indices and counts before loading', () => {
  const count: PartialWindow = {
    use_partial_loading: true, partial_mode: 'event_count',
    event_start_index: partialInput('37'), event_count: partialInput('91'),
  };
  const total = metadata.rxte.total_events;
  expect(partialWindowError(count, total)).toBeNull();
  expect(partialInput('0')).toBe(0);
  expect(partialInput('37.9')).toBe(37.9);
  for (const invalid of ['0', '', '91.5', '-1']) {
    expect(partialWindowError({ ...count, event_count: partialInput(invalid) }, total)).toMatch(/event count/);
  }
  for (const invalid of ['', '37.9', '-1', String(total)]) {
    expect(partialWindowError({ ...count, event_start_index: partialInput(invalid) }, total)).toMatch(/index/);
  }
  expect(partialWindowError({ ...count, event_count: '', use_partial_loading: false })).toBeNull();
});

it('preserves fractional AstroSat bounds, zero endpoint and incomplete edits through workspace restoration', () => {
  const [low, high] = metadata.crabEndpoints.time_range;
  const key = 'DataIngestion/index.tsx:timeRangeEnd:13';
  restoreWorkspaceSession({ version: 1, fields: { [key]: high } });
  const bounds = renderHook(() => usePartialInput(key, 100));
  const error = () => partialWindowError({
    use_partial_loading: true, partial_mode: 'time_range',
    time_range_start: partialInput(String(low)), time_range_end: bounds.result.current[0],
  });
  expect(bounds.result.current[0]).toBe(high);
  expect(error()).toBeNull();
  expect(getWorkspaceChanges().dirty).toBe(false);
  act(() => bounds.result.current[1](partialInput('0')));
  expect(error()).toMatch(/later/);
  expect(workspaceSession().fields[key]).toBe(0);
  act(() => bounds.result.current[1](partialInput('')));
  const saved = workspaceSession();
  expect(getWorkspaceChanges().dirty).toBe(true);
  act(() => restoreWorkspaceSession());
  expect(bounds.result.current[0]).toBe(100);
  act(() => restoreWorkspaceSession(saved));
  expect(bounds.result.current[0]).toBe('');
  expect(error()).toMatch(/both times/);
  act(() => bounds.result.current[1](partialInput(String(high))));
  expect(error()).toBeNull();
  expect(bounds.result.current[0]).toBe(high);
  bounds.unmount();
});
