import { EventEmitter } from 'node:events';
import { describe, expect, it, vi } from 'vitest';
import { watchWorkspaceDocument } from '../../electron/workspaceDocument';
import { WorkspaceActionGate } from '../../electron/workspaceActionGate';
import type { WorkspaceActionRequest } from '@/types/workspaceCommands';

describe('owned renderer document lifetime', () => {
  it.each([
    ['hash route', { isMainFrame: true, isSameDocument: true }],
    ['subframe document', { isMainFrame: false, isSameDocument: false }],
  ])('keeps registered actions available after %s navigation and spinner events', async (_label, navigation) => {
    const contents = new EventEmitter();
    const requests: WorkspaceActionRequest[] = [];
    const confirmUnavailable = vi.fn(async () => false);
    const gate = new WorkspaceActionGate({ sendRequest: (request) => requests.push(request), confirmUnavailable });
    gate.updateState({ revision: 3, dirty: true, busy: false });
    gate.setRendererReady(true);
    const invalidate = vi.fn(() => gate.setRendererReady(false));
    const stop = watchWorkspaceDocument(contents as unknown as Parameters<typeof watchWorkspaceDocument>[0], invalidate);

    // Electron can spin without replacing the SPA document. Its native menu
    // and guarded-action subscriptions must remain authoritative afterward.
    contents.emit('did-start-loading');
    contents.emit('did-start-navigation', navigation);
    contents.emit('did-navigate-in-page');
    expect(invalidate).not.toHaveBeenCalled();
    const perform = vi.fn();
    const completion = gate.run('restart', perform);
    await Promise.resolve();
    expect(requests).toHaveLength(1);
    expect(confirmUnavailable).not.toHaveBeenCalled();
    gate.respond({ id: requests[0].id, allow: true, revision: 3, discard: true });
    expect(await completion).toBe(true);
    expect(perform).toHaveBeenCalledOnce();
    stop();
  });

  it.each(['document replacement', 'renderer crash'])('invalidates the registered guard after %s', async (reason) => {
    const contents = new EventEmitter();
    const sendRequest = vi.fn();
    const confirmUnavailable = vi.fn(async () => false);
    const gate = new WorkspaceActionGate({ sendRequest, confirmUnavailable });
    gate.updateState({ revision: 3, dirty: true, busy: false });
    gate.setRendererReady(true);
    const invalidate = vi.fn(() => gate.setRendererReady(false));
    const stop = watchWorkspaceDocument(contents as unknown as Parameters<typeof watchWorkspaceDocument>[0], invalidate);
    if (reason === 'document replacement') {
      contents.emit('did-start-navigation', { isMainFrame: true, isSameDocument: false });
    } else contents.emit('render-process-gone');
    expect(invalidate).toHaveBeenCalledOnce();
    const perform = vi.fn();
    expect(await gate.run('quit', perform)).toBe(false);
    expect(sendRequest).not.toHaveBeenCalled();
    expect(confirmUnavailable).toHaveBeenCalledOnce();
    expect(perform).not.toHaveBeenCalled();
    stop();
    contents.emit('render-process-gone');
    expect(invalidate).toHaveBeenCalledOnce();
  });
});
