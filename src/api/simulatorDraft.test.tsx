import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { OBSERVATION_DRAFT_KEY, RECOVERY_DRAFT_KEY, useObservationDraft, useRecoveryDraft } from './simulatorDraft';
import { readWorkspaceField, restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from './workspaceSession';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from './workspaceChanges';

const observation = {
  outputName: 'recorded-observation', duration: '64', dt: '0.015625', meanRate: '200',
  redRms: '0.1', redTimescale: '2', qpoRms: '0.2', qpoFrequency: '8', qpoFwhm: '1',
  gtiText: '', segmentSize: '8', generateEvents: false, seed: '41',
};
const recovery = {
  selectedObservation: 'immutable-observation-choice', outputName: 'recorded-recovery', calibrationTrials: '64',
  nullTrials: '32', injectionTrials: '32', injectionRms: '0.1, 0.25', alpha: '0.05', seed: '42',
  minFreq: '2', maxFreq: '16', maxIterations: '500', starts: '3', localizationTolerance: '',
  parameters: {
    noise: { value: '2', lower: '0.1', upper: '100', fixed: false },
    continuum_amplitude: { value: '0', lower: '0', upper: '1000', fixed: true },
    continuum_index: { value: '1', lower: '-5', upper: '10', fixed: true },
    lorentzian_amplitude: { value: '0', lower: '0', upper: '100', fixed: false },
    lorentzian_frequency: { value: '8', lower: '4', upper: '12', fixed: false },
    lorentzian_fwhm: { value: '1', lower: '0.125', upper: '4', fixed: false },
  },
};
const renderDrafts = () => renderHook(() => ({ observation: useObservationDraft(), recovery: useRecoveryDraft() }));

describe('simulator raw drafts preserve observation and recovery work independently', () => {
  it('shows scientific defaults without initializing either absent draft or marking an edit', () => {
    resetWorkspaceChanges();
    const before = workspaceSession();
    const mounted = renderDrafts();
    expect(mounted.result.current.observation.text('outputName')).toBe('simulated_observation');
    expect(mounted.result.current.observation.text('duration')).toBe('64');
    expect(mounted.result.current.observation.flag('generateEvents')).toBe(false);
    expect(mounted.result.current.recovery.text('outputName')).toBe('injection_recovery');
    expect(mounted.result.current.recovery.text('alpha')).toBe('0.05');
    expect(mounted.result.current.observation.isCurrent()).toBe(true);
    expect(mounted.result.current.recovery.isCurrent()).toBe(true);
    expect(readWorkspaceField(OBSERVATION_DRAFT_KEY)).toBeUndefined();
    expect(readWorkspaceField(RECOVERY_DRAFT_KEY)).toBeUndefined();
    mounted.rerender();
    expect(workspaceSession()).toEqual(before);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it.each([
    ['observation', OBSERVATION_DRAFT_KEY, null],
    ['observation', OBSERVATION_DRAFT_KEY, 64],
    ['recovery', RECOVERY_DRAFT_KEY, 'unrecognized draft'],
    ['recovery', RECOVERY_DRAFT_KEY, ['old', 'wire', 'value']],
    ['recovery', RECOVERY_DRAFT_KEY, {}],
  ] as const)('keeps malformed whole %s draft at %s with value %j untouched and clean while observed', (kind, key, malformed) => {
    restoreWorkspaceSession({ version: 1, fields: { [key]: malformed } });
    resetWorkspaceChanges();
    const mounted = renderDrafts();
    const active = mounted.result.current[kind];
    expect(active.malformed).toBe(true);
    expect(active.text('outputName')).toBe('');
    expect(active.text('seed')).toBe('');
    expect(active.isCurrent()).toBe(true);
    mounted.rerender();
    expect(workspaceSession().fields[key]).toEqual(malformed);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it('does not turn a malformed restored event-generation flag into an implicit true value', () => {
    const malformed = { ...observation, generateEvents: 'true', extension: { keep: ['source advisory'] } };
    restoreWorkspaceSession({ version: 1, fields: { [OBSERVATION_DRAFT_KEY]: malformed } });
    resetWorkspaceChanges();
    const mounted = renderDrafts();
    expect(mounted.result.current.observation.malformed).toBe(true);
    expect(mounted.result.current.observation.flag('generateEvents')).toBe(false);
    expect(workspaceSession().fields[OBSERVATION_DRAFT_KEY]).toEqual(malformed);
    expect(getWorkspaceChanges().dirty).toBe(false);
    act(() => mounted.result.current.observation.update('generateEvents', true));
    expect(mounted.result.current.observation.malformed).toBe(false);
    expect(mounted.result.current.observation.flag('generateEvents')).toBe(true);
    expect(workspaceSession().fields[OBSERVATION_DRAFT_KEY]).toEqual({ ...malformed, generateEvents: true });
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('retains malformed parameter entries and extra recovery metadata until those exact fields are edited', () => {
    const malformedParameters = { ...recovery.parameters, noise: { value: 2, lower: '0.1', upper: '10', fixed: 'invalid' } };
    const saved = { ...recovery, parameters: malformedParameters, extension: { keep: 'this scientific advisory' } };
    restoreWorkspaceSession({ version: 1, fields: { [RECOVERY_DRAFT_KEY]: saved } });
    resetWorkspaceChanges();
    const mounted = renderDrafts();
    expect(mounted.result.current.recovery.value('parameters')).toEqual(malformedParameters);
    expect(getWorkspaceChanges().dirty).toBe(false);
    act(() => mounted.result.current.recovery.update('outputName', 'unsent-next-recovery'));
    expect(workspaceSession().fields[RECOVERY_DRAFT_KEY]).toEqual({ ...saved, outputName: 'unsent-next-recovery' });
    markWorkspaceSaved(captureWorkspaceRevision());
    const revision = getWorkspaceChanges().revision;
    act(() => mounted.result.current.recovery.update('outputName', 'unsent-next-recovery'));
    expect(getWorkspaceChanges().revision).toBe(revision);
    expect(getWorkspaceChanges().dirty).toBe(false);
    const repaired = { ...malformedParameters, noise: { value: '2', lower: '0.1', upper: '10', fixed: false } };
    act(() => mounted.result.current.recovery.update('parameters', repaired));
    expect(workspaceSession().fields[RECOVERY_DRAFT_KEY]).toEqual({ ...saved, outputName: 'unsent-next-recovery', parameters: repaired });
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('invalidates an old callback only for the draft that changed before React commits', () => {
    const mounted = renderDrafts();
    const oldObservation = mounted.result.current.observation.isCurrent;
    const oldRecovery = mounted.result.current.recovery.isCurrent;
    act(() => {
      mounted.result.current.observation.update('seed', '41');
      expect(oldObservation()).toBe(false);
      expect(oldRecovery()).toBe(true);
    });
    expect(mounted.result.current.observation.isCurrent()).toBe(true);
    const currentObservation = mounted.result.current.observation.isCurrent;
    const beforeRecoveryEdit = mounted.result.current.recovery.isCurrent;
    act(() => {
      setWorkspaceFields({ [RECOVERY_DRAFT_KEY]: recovery });
      expect(beforeRecoveryEdit()).toBe(false);
      expect(currentObservation()).toBe(true);
    });
    expect(mounted.result.current.recovery.isCurrent()).toBe(true);
    expect(workspaceSession().fields[OBSERVATION_DRAFT_KEY]).toMatchObject({ seed: '41' });
    expect(workspaceSession().fields[RECOVERY_DRAFT_KEY]).toEqual(recovery);
  });

  it('notifies both mounted forms after project restoration and fences their previous raw snapshots', () => {
    restoreWorkspaceSession({ version: 1, fields: { [OBSERVATION_DRAFT_KEY]: observation, [RECOVERY_DRAFT_KEY]: recovery } });
    resetWorkspaceChanges();
    const mounted = renderDrafts();
    const oldObservation = mounted.result.current.observation.isCurrent;
    const oldRecovery = mounted.result.current.recovery.isCurrent;
    act(() => {
      restoreWorkspaceSession({ version: 1, fields: {
        [OBSERVATION_DRAFT_KEY]: { ...observation, seed: '101' },
        [RECOVERY_DRAFT_KEY]: { ...recovery, seed: '102', selectedObservation: 'restored-observation' },
      } });
      expect(oldObservation()).toBe(false);
      expect(oldRecovery()).toBe(false);
    });
    expect(mounted.result.current.observation.text('seed')).toBe('101');
    expect(mounted.result.current.recovery.text('seed')).toBe('102');
    expect(mounted.result.current.recovery.text('selectedObservation')).toBe('restored-observation');
    expect(mounted.result.current.observation.isCurrent()).toBe(true);
    expect(mounted.result.current.recovery.isCurrent()).toBe(true);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it('repairs an unusable whole recovery draft only after explicit editing and leaves its parent selection empty', () => {
    restoreWorkspaceSession({ version: 1, fields: { [RECOVERY_DRAFT_KEY]: 'malformed whole recovery draft' } });
    resetWorkspaceChanges();
    const mounted = renderDrafts();
    expect(readWorkspaceField(RECOVERY_DRAFT_KEY)).toBe('malformed whole recovery draft');
    expect(getWorkspaceChanges().dirty).toBe(false);
    act(() => mounted.result.current.recovery.update('outputName', 'repaired-recovery'));
    expect(mounted.result.current.recovery.text('outputName')).toBe('repaired-recovery');
    expect(mounted.result.current.recovery.text('selectedObservation')).toBe('');
    expect(getWorkspaceChanges().dirty).toBe(true);
  });
});
