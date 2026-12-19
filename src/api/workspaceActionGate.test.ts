import { describe, expect, it } from 'vitest';
import { WorkspaceActionGate } from '../../electron/workspaceActionGate';

/** Pure authority validation independent of backend data or native dialogs. */
describe('native workspace document revision metadata', () => {
  it('accepts a new document revision zero and owns its state snapshot', () => {
    const gate = new WorkspaceActionGate({ sendRequest: () => undefined, confirmUnavailable: async () => false });
    gate.updateState({ revision: 100, dirty: true, busy: false });
    const document = { revision: 0, dirty: false, busy: false };
    gate.updateState(document);
    document.dirty = true;
    expect(gate.getState()).toEqual({ revision: 0, dirty: false, busy: false });
    expect(() => gate.updateState({ revision: NaN, dirty: false, busy: false })).toThrow('Invalid workspace state');
  });
});
