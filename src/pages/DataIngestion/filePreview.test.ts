import { act, renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { acceptsPreview, partialKeys, partialWindowError, usePartialInput } from './partialWindow';
import metadata from '@/test/missionFileMetadata.json';
import { describeFileTiming, describeRowRequest, previewDefaults, suggestedWindow } from './filePreview';

// tests.check_rxte_batch metadata captures granted previews of both observations.
it('distinguishes the AstroSat parent header from sampled Crab photon endpoints', () => {
  const parent = describeFileTiming(metadata.crab);
  const sampled = describeFileTiming(metadata.crabEndpoints);
  expect(parent.message).toContain('Header span 7260.72 s');
  expect(parent.message).toContain('Verify exposure');
  expect(parent.goodTime).toBeNull();
  expect(sampled.message).toContain('Endpoint span 0.67 s');
  expect(sampled.goodTime).toBeNull();
});

it('reports RXTE good time separately and limits available rows to the selected file', () => {
  const { rxte, crab } = metadata;
  const timing = describeFileTiming(rxte);
  expect(timing.message).toContain('Header span 102.00 s');
  expect(timing.goodTime).toBe('99.004355 s');
  expect(describeRowRequest(37, 91, rxte.total_events)).toBe('Request up to 91 events from index 37.');
  expect(describeRowRequest(37, 10000, crab.total_events)).toContain('Only 963 rows remain');
  expect(describeRowRequest(crab.total_events, 91, crab.total_events)).toMatch(/must be below/);
  expect(describeRowRequest(37, 10000)).not.toContain('remain');
});

it('uses the measured common GTI for absolute bounds and refuses offsets without a GTI', () => {
  const { rxte, crabEndpoints } = metadata;
  expect(suggestedWindow(rxte, 'absolute').times).toEqual(rxte.gti_list[0]);
  expect(suggestedWindow(rxte, 'gti_start').times).toEqual([0, 100]);
  expect(suggestedWindow(crabEndpoints, 'absolute').times).toEqual(crabEndpoints.suggested_time_range);
  expect(suggestedWindow(crabEndpoints, 'gti_start').times).toBeUndefined();
  const window = { use_partial_loading: true, time_origin: 'gti_start' } as const;
  expect(partialWindowError(window, rxte.total_events, rxte.gti_count)).toBeNull();
  expect(partialWindowError(window, crabEndpoints.total_events, crabEndpoints.gti_count)).toMatch(/no GTI/);
});

it('ignores a cancelled RXTE preview and accepts the next Crab preview', () => {
  restoreWorkspaceSession();
  const previous = new AbortController();
  const next = new AbortController();
  expect(previewDefaults(metadata.rxte, previous.signal).times).toEqual([0, 100]);
  previous.abort();
  expect(previewDefaults(metadata.rxte, previous.signal)).toEqual({});
  expect(previewDefaults(metadata.crabEndpoints, next.signal).times).toEqual(metadata.crabEndpoints.suggested_time_range);
});

it('preserves M82 time and row edits before and during preview, including restored drafts', () => {
  restoreWorkspaceSession();
  const inputs = renderHook(() => ({
    start: usePartialInput(partialKeys.start, 0),
    end: usePartialInput(partialKeys.end, 100),
    index: usePartialInput(partialKeys.index, 0),
  }));
  act(() => inputs.result.current.start[1](2));
  const pending = new AbortController();
  expect(previewDefaults(metadata.rxte, pending.signal).times).toBeUndefined();
  expect(previewDefaults(metadata.rxte, undefined, 'absolute').times).toBeUndefined();
  act(() => inputs.result.current.end[1](10));
  act(() => inputs.result.current.index[1](37));
  const saved = workspaceSession();
  act(() => restoreWorkspaceSession(saved));
  expect(previewDefaults(metadata.rxte, pending.signal)).toEqual({ times: undefined, count: undefined });
  expect(inputs.result.current.start[0]).toBe(2);
  expect(inputs.result.current.end[0]).toBe(10);
  expect(acceptsPreview(partialKeys.index, 0)).toBe(false);
  const times = suggestedWindow(metadata.rxte).times!;
  act(() => {
    inputs.result.current.start[1](times[0], 'automatic');
    inputs.result.current.end[1](times[1], 'automatic');
  });
  expect(previewDefaults(metadata.crab, pending.signal).times?.[0]).toBe(metadata.crab.time_range[0]);
  act(() => inputs.result.current.end[1](100));
  expect(previewDefaults(metadata.crab, pending.signal).times).toBeUndefined();
  inputs.unmount();
  // A project saved before edit tracking has only the original numeric fields.
  restoreWorkspaceSession({ version: 1, fields: { [partialKeys.end]: 10 } });
  expect(previewDefaults(metadata.rxte, pending.signal).times).toBeUndefined();
  restoreWorkspaceSession();
});
