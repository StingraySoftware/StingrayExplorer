import { renderHook } from '@testing-library/react';
import { expect, it } from 'vitest';
import { archiveApi } from '@/api/archiveApi';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { archiveDownloadNotice, useArchiveOperations } from './useArchiveOperations';

// GX 349+2, PN_source_lightcurve_raw.lc, primary OBS_ID and DATE-OBS.
// Only the observation identifiers are used. Both requests are cancelled
// before dispatch and must never require the remote archive.
const observation = { mission: 'XMM-Newton', obsid: '0506110101', obs_time: '2008-03-19T16:42:41' };

it('cancels the actual file-list request before dispatch when the dialog closes', async () => {
  const { result, unmount } = renderHook(useArchiveOperations);
  const { signal, id } = result.current.beginListing();
  const response = archiveApi.listObservationFiles(observation, signal);
  result.current.invalidate();
  expect(signal.aborted).toBe(true);
  expect(result.current.operationId.current).toBeGreaterThan(id);
  expect(await response).toMatchObject({ success: false, error: 'cancelled', data: null });
  const notice = archiveDownloadNotice(signal.reason, signal, false);
  expect(notice.type).toBe('warning');
  expect(notice.title).toBe('Cancellation requested');
  expect(notice.message).toMatch(/may already have been saved.*Check the destination/i);
  unmount();
});

it('cancels only the obsolete listing on retry, project restore and unmount', async () => {
  const { result, unmount } = renderHook(useArchiveOperations);
  const first = result.current.beginListing();
  const second = result.current.beginListing();
  expect(first.signal.aborted).toBe(true);
  expect(second.signal.aborted).toBe(false);
  expect(second.id).toBeGreaterThan(first.id);
  restoreWorkspaceSession(workspaceSession());
  expect(second.signal.aborted).toBe(true);
  expect(result.current.controller.current).toBeNull();
  const third = result.current.beginListing();
  expect(third.signal.aborted).toBe(false);
  unmount();
  expect(third.signal.aborted).toBe(true);
  const reply = await archiveApi.listObservationFiles(observation, third.signal);
  expect(reply).toMatchObject({ success: false, error: 'cancelled', data: null });
});
