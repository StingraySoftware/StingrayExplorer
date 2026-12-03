import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { PSD_ASSESSMENT_DRAFT_KEY, useAssessmentDraft } from './assessmentDraft';
import { captureWorkspaceRevision, getWorkspaceChanges, markWorkspaceSaved, resetWorkspaceChanges } from './workspaceChanges';
import { readWorkspaceField, restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from './workspaceSession';

const validDraft = {
  nullFit: 'recorded-null-identity', alternativeFit: 'recorded-alternative-identity', posterior: 'recorded-posterior-identity',
  outputName: 'saved-assessment', simulations: '64', seed: '139', maxIterations: '700', starts: '4',
};

describe('assessment drafts preserve wire values until an explicit edit', () => {
  it('displays defaults without inserting an absent field or creating an unsaved edit', () => {
    resetWorkspaceChanges();
    const before = workspaceSession();
    const mounted = renderHook(useAssessmentDraft);
    expect(mounted.result.current.malformed).toBe(false);
    expect(mounted.result.current.text('nullFit')).toBe('');
    expect(mounted.result.current.text('outputName')).toBe('psd_assessment');
    expect(mounted.result.current.text('simulations')).toBe('256');
    expect(mounted.result.current.isCurrent()).toBe(true);
    expect(readWorkspaceField(PSD_ASSESSMENT_DRAFT_KEY)).toBeUndefined();
    mounted.rerender();
    expect(workspaceSession()).toEqual(before);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it.each([null, 64, 'malformed draft', ['unrecognized', 'wire value'], {}])('leaves the malformed whole draft %j untouched and clean when observed', (malformed) => {
    restoreWorkspaceSession({ version: 1, fields: { [PSD_ASSESSMENT_DRAFT_KEY]: malformed } });
    resetWorkspaceChanges();
    const mounted = renderHook(useAssessmentDraft);
    expect(mounted.result.current.malformed).toBe(true);
    expect(mounted.result.current.text('nullFit')).toBe('');
    expect(mounted.result.current.text('alternativeFit')).toBe('');
    expect(mounted.result.current.text('posterior')).toBe('');
    expect(mounted.result.current.text('simulations')).toBe('');
    expect(mounted.result.current.text('outputName')).toBe('');
    mounted.rerender();
    expect(workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY]).toEqual(malformed);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it('preserves other nested values and unknown metadata when one field is explicitly repaired', () => {
    const malformed = { ...validDraft, simulations: { saved: 64 }, extension: { advisory: ['keep this'] } };
    restoreWorkspaceSession({ version: 1, fields: { [PSD_ASSESSMENT_DRAFT_KEY]: malformed } });
    resetWorkspaceChanges();
    const mounted = renderHook(useAssessmentDraft);
    expect(mounted.result.current.text('simulations')).toBe('');
    expect(mounted.result.current.text('seed')).toBe('139');
    expect(mounted.result.current.malformed).toBe(true);
    expect(workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY]).toEqual(malformed);
    act(() => mounted.result.current.update('outputName', 'new-unsent-assessment'));
    expect(workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY]).toEqual({ ...malformed, outputName: 'new-unsent-assessment' });
    expect(mounted.result.current.malformed).toBe(true);
    expect(getWorkspaceChanges().dirty).toBe(true);
    markWorkspaceSaved(captureWorkspaceRevision());
    const revision = getWorkspaceChanges().revision;
    act(() => mounted.result.current.update('outputName', 'new-unsent-assessment'));
    expect(getWorkspaceChanges().revision).toBe(revision);
    expect(getWorkspaceChanges().dirty).toBe(false);
    act(() => mounted.result.current.update('simulations', '64'));
    expect(mounted.result.current.malformed).toBe(false);
    expect(workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY]).toEqual({ ...malformed, outputName: 'new-unsent-assessment', simulations: '64' });
    expect(getWorkspaceChanges().dirty).toBe(true);
  });

  it('notifies mounted draft readers for explicit raw updates and project restoration', () => {
    const mounted = renderHook(useAssessmentDraft);
    const initialAuthority = mounted.result.current.isCurrent;
    act(() => {
      setWorkspaceFields({ [PSD_ASSESSMENT_DRAFT_KEY]: validDraft });
      expect(initialAuthority()).toBe(false);
    });
    expect(mounted.result.current.text('nullFit')).toBe(validDraft.nullFit);
    expect(mounted.result.current.text('simulations')).toBe('64');
    expect(mounted.result.current.malformed).toBe(false);
    expect(mounted.result.current.isCurrent()).toBe(true);
    markWorkspaceSaved(captureWorkspaceRevision());
    const beforeRestoreAuthority = mounted.result.current.isCurrent;
    act(() => {
      restoreWorkspaceSession({ version: 1, fields: { [PSD_ASSESSMENT_DRAFT_KEY]: { ...validDraft, simulations: '128', posterior: 'restored-posterior' } } });
      expect(beforeRestoreAuthority()).toBe(false);
    });
    expect(mounted.result.current.text('simulations')).toBe('128');
    expect(mounted.result.current.text('posterior')).toBe('restored-posterior');
    expect(mounted.result.current.isCurrent()).toBe(true);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it('repairs a malformed whole draft only after an explicit edit and leaves all scientific selections empty', () => {
    restoreWorkspaceSession({ version: 1, fields: { [PSD_ASSESSMENT_DRAFT_KEY]: 'malformed whole draft' } });
    resetWorkspaceChanges();
    const mounted = renderHook(useAssessmentDraft);
    expect(readWorkspaceField(PSD_ASSESSMENT_DRAFT_KEY)).toBe('malformed whole draft');
    expect(getWorkspaceChanges().dirty).toBe(false);
    act(() => mounted.result.current.update('simulations', '64'));
    expect(mounted.result.current.text('simulations')).toBe('64');
    expect(mounted.result.current.text('nullFit')).toBe('');
    expect(mounted.result.current.text('alternativeFit')).toBe('');
    expect(mounted.result.current.text('posterior')).toBe('');
    expect(workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY]).toMatchObject({ nullFit: '', alternativeFit: '', posterior: '', simulations: '64' });
    expect(getWorkspaceChanges().dirty).toBe(true);
  });
});
