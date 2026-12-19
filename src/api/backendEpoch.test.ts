import { afterEach, describe, expect, it } from 'vitest';
import { captureBackendEpoch, isBackendEpochCurrent, publishBackendEpoch } from './backendEpoch';

afterEach(() => publishBackendEpoch(null, true));

describe('managed backend request lifetime', () => {
  it('invalidates an old request even when loss and recovery share a generation', () => {
    publishBackendEpoch(1, true);
    const before = captureBackendEpoch();
    publishBackendEpoch(1, false);
    publishBackendEpoch(1, true);
    expect(isBackendEpochCurrent(before)).toBe(false);
    expect(isBackendEpochCurrent(captureBackendEpoch())).toBe(true);
  });

  it('does not treat an unchanged readiness announcement as a new process', () => {
    publishBackendEpoch(5, true);
    const before = captureBackendEpoch();
    publishBackendEpoch(5, true);
    expect(isBackendEpochCurrent(before)).toBe(true);
  });
});
