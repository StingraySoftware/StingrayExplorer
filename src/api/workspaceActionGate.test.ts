import { describe, expect, it, vi } from 'vitest';
import { WorkspaceActionGate } from '../../electron/workspaceActionGate';
import type { WorkspaceActionRequest } from '@/types/workspaceCommands';

function harness() {
  const requests: WorkspaceActionRequest[] = [];
  const confirmUnavailable = vi.fn(async () => false);
  const gate = new WorkspaceActionGate({ sendRequest: (request) => requests.push(request), confirmUnavailable });
  return { gate, requests, confirmUnavailable };
}

describe('native workspace action approval', () => {
  it('refreshes through the renderer even when the last cached state is clean', async () => {
    const { gate, requests } = harness();
    gate.setRendererReady(true);
    const perform = vi.fn();
    const completion = gate.run('quit', perform);
    await Promise.resolve();
    expect(perform).not.toHaveBeenCalled();
    expect(requests).toHaveLength(1);
    expect(gate.respond({ id: requests[0].id, allow: true, revision: 0 })).toBe(completion);
    expect(await completion).toBe(true);
    expect(perform).toHaveBeenCalledOnce();
  });

  it('coalesces duplicate quit approval and execution, and refuses a competing action', async () => {
    const { gate, requests } = harness();
    gate.setRendererReady(true);
    const perform = vi.fn();
    const quit = gate.run('quit', perform);
    expect(gate.run('quit', perform)).toBe(quit);
    expect(await gate.run('restart', perform)).toBe(false);
    await Promise.resolve();
    gate.respond({ id: requests[0].id, allow: true, revision: 0 });
    expect(await quit).toBe(true);
    expect(perform).toHaveBeenCalledOnce();
  });

  it('rejects stale approval after an edit, then permits a fresh explicit discard', async () => {
    const { gate, requests } = harness();
    gate.setRendererReady(true);
    gate.updateState({ revision: 4, dirty: true, busy: false });
    const perform = vi.fn();
    const first = gate.run('restart', perform);
    await Promise.resolve();
    gate.updateState({ revision: 5, dirty: true, busy: false });
    gate.respond({ id: requests[0].id, allow: true, revision: 4, discard: true });
    expect(await first).toBe(false);
    expect(perform).not.toHaveBeenCalled();
    const second = gate.run('restart', perform);
    await Promise.resolve();
    gate.respond({ id: requests[1].id, allow: true, revision: 5, discard: true });
    expect(await second).toBe(true);
  });

  it('requires save completion or explicit discard, and never interrupts project publication', async () => {
    const { gate, requests } = harness();
    gate.setRendererReady(true);
    gate.updateState({ revision: 2, dirty: true, busy: false });
    const perform = vi.fn();
    const dirty = gate.run('close', perform);
    await Promise.resolve();
    gate.respond({ id: requests[0].id, allow: true, revision: 2 });
    expect(await dirty).toBe(false);
    gate.updateState({ revision: 2, dirty: false, busy: true });
    const saving = gate.run('close', perform);
    await Promise.resolve();
    gate.respond({ id: requests[1].id, allow: true, revision: 2, discard: true });
    expect(await saving).toBe(false);
    gate.updateState({ revision: 2, dirty: false, busy: false });
    const saved = gate.run('close', perform);
    await Promise.resolve();
    gate.respond({ id: requests[2].id, allow: true, revision: 2 });
    expect(await saved).toBe(true);
    expect(perform).toHaveBeenCalledOnce();
  });

  it('cancels if the renderer disappears and ignores the abandoned response', async () => {
    const { gate, requests, confirmUnavailable } = harness();
    gate.setRendererReady(true);
    gate.updateState({ revision: 7, dirty: true, busy: false });
    const perform = vi.fn();
    const first = gate.run('quit', perform);
    await Promise.resolve();
    gate.setRendererReady(false);
    expect(await first).toBe(false);
    expect(await gate.respond({ id: requests[0].id, allow: true, revision: 7, discard: true })).toBe(false);
    expect(perform).not.toHaveBeenCalled();
    expect(await gate.run('quit', perform)).toBe(false);
    expect(confirmUnavailable).toHaveBeenCalledOnce();
    confirmUnavailable.mockResolvedValueOnce(true);
    expect(await gate.run('quit', perform)).toBe(true);
    expect(perform).toHaveBeenCalledOnce();
  });

  it('accepts a new document revision zero and owns its state snapshot', () => {
    const { gate } = harness();
    gate.updateState({ revision: 100, dirty: true, busy: false });
    const document = { revision: 0, dirty: false, busy: false };
    gate.updateState(document);
    document.dirty = true;
    expect(gate.getState()).toEqual({ revision: 0, dirty: false, busy: false });
    expect(() => gate.updateState({ revision: NaN, dirty: false, busy: false })).toThrow('Invalid workspace state');
  });

  it.each(['new-publication', 'renderer-recovered'] as const)('rejects native fallback approval after %s', async (change) => {
    const { gate, confirmUnavailable } = harness();
    let confirm!: (allowed: boolean) => void;
    confirmUnavailable.mockImplementationOnce(() => new Promise((resolve) => { confirm = resolve; }));
    gate.updateState({ revision: 1, dirty: true, busy: false });
    const perform = vi.fn();
    const completion = gate.run('quit', perform);
    await Promise.resolve();
    if (change === 'new-publication') gate.updateState({ revision: 2, dirty: true, busy: true });
    else gate.setRendererReady(true);
    confirm(true);
    expect(await completion).toBe(false);
    expect(perform).not.toHaveBeenCalled();
  });

  it.each([false, true])('blocks new input throughout approved execution and restores it on failure=%s', async (fails) => {
    const requests: WorkspaceActionRequest[] = [];
    const blocked: boolean[] = [];
    let finish!: () => void;
    let fail!: (error: Error) => void;
    const stopped = new Promise<void>((resolve, reject) => { finish = resolve; fail = reject; });
    const gate = new WorkspaceActionGate({
      sendRequest: (request) => requests.push(request),
      confirmUnavailable: async () => false,
      setExecutionBlocked: (value) => blocked.push(value),
    });
    gate.setRendererReady(true);
    const operation = gate.run('quit', () => stopped);
    await Promise.resolve();
    expect(blocked).toEqual([]);
    expect(gate.respond({ id: requests[0].id, allow: true, revision: 0 })).toBe(operation);
    await Promise.resolve();
    expect(blocked).toEqual([true]);
    if (fails) {
      fail(new Error('stop failed'));
      await expect(operation).rejects.toThrow('stop failed');
    } else {
      finish();
      expect(await operation).toBe(true);
    }
    expect(blocked).toEqual([true, false]);
  });
});
