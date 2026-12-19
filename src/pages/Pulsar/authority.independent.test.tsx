import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { PULSAR_DEFAULTS, PULSAR_DRAFT_KEYS, usePulsarDraft } from '@/api/pulsarDraft';
import { pulsarSessions, type PulsarOperation } from '@/api/pulsarSession';
import { restoreAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import measured from '@/test/nustarPulsarUnderflow.json';
import rxte from '@/test/rxteEventCatalog.json';
import { usePulsarAuthority } from './usePulsarAuthority';

const operations: PulsarOperation[] = ['search', 'fold', 'phaseogram'];

const sourceA = JSON.stringify([measured.search.source_event_list.name, measured.search.source_event_list.result_id]);
const sourceB = JSON.stringify([rxte.original[0].name, rxte.original[0].dataset_id]);

function authority(operation: PulsarOperation) {
  const key = PULSAR_DRAFT_KEYS[operation];
  const saved = workspaceSession().fields[key];
  const previous = saved !== null && typeof saved === 'object' && !Array.isArray(saved) ? saved : PULSAR_DEFAULTS[operation];
  const selectedSource = sourceA;
  act(() => setWorkspaceFields({ [key]: { ...previous, selectedSource } }));
  const initial = { key: JSON.stringify([captureBackendEpoch().version, selectedSource]), missing: false };
  return renderHook(({ key, missing }) => {
    const draft = usePulsarDraft(operation);
    return { draft, authority: usePulsarAuthority(pulsarSessions[operation], key, missing, draft.isCurrent) };
  }, { initialProps: initial });
}

beforeEach(() => {
  publishBackendEpoch(1, true);
  for (const session of Object.values(pulsarSessions)) {
    session.invalidate();
    session.selectSource('');
  }
});
afterEach(() => {
  cleanup();
  publishBackendEpoch(null, true);
});

describe.each(operations)('independent %s authority interleavings', (operation) => {
  it('refuses an old committed callback during a same-generation backend restart before React commits', () => {
    const view = authority(operation);
    const previous = view.result.current.authority;
    expect(previous.capture()).not.toBeNull();
    act(() => {
      publishBackendEpoch(1, false);
      publishBackendEpoch(1, true);
      expect(previous.capture()).toBeNull();
      expect(previous.canCancel()).toBe(false);
    });
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, sourceA]), missing: false });
    expect(view.result.current.authority.capture()).not.toBeNull();
  });

  it('refuses the previously enabled callback immediately after an external invalid raw draft edit', () => {
    const view = authority(operation);
    const previous = view.result.current.authority.capture;
    act(() => {
      setWorkspaceFields({ [PULSAR_DRAFT_KEYS[operation]]: { ...PULSAR_DEFAULTS[operation], frequency: '' } });
      expect(previous()).toBeNull();
    });
    expect(view.result.current.draft.text('frequency')).toBe('');
  });

  it('does not regain previous request authority after the source changes away and back', () => {
    const view = authority(operation);
    const session = pulsarSessions[operation];
    const oldSource = view.result.current.authority.capture();
    expect(oldSource).not.toBeNull();
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, sourceB]), missing: false });
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, sourceA]), missing: false });
    expect(session.isSourceCurrent(oldSource!)).toBe(false);
    expect(view.result.current.authority.capture()).not.toBeNull();
  });

  it('invalidates an already submitted source token when its catalog entry disappears and later returns', () => {
    const view = authority(operation);
    const source = view.result.current.authority.capture();
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, sourceA]), missing: true });
    expect(pulsarSessions[operation].isSourceCurrent(source!)).toBe(false);
    view.rerender({ key: JSON.stringify([captureBackendEpoch().version, sourceA]), missing: false });
    expect(pulsarSessions[operation].isSourceCurrent(source!)).toBe(false);
  });

  it('rejects project restoration even when it restores an equivalent source and draft before React commits', () => {
    restoreWorkspaceSession({ version: 1, fields: { [PULSAR_DRAFT_KEYS[operation]]: { ...PULSAR_DEFAULTS[operation] } } });
    const view = authority(operation);
    const previous = view.result.current.authority.capture;
    const priorWorkspace = workspaceSession();
    act(() => {
      restoreWorkspaceSession(structuredClone(priorWorkspace));
      restoreAnalyses({});
      expect(previous()).toBeNull();
    });
    expect(view.result.current.authority.capture()).not.toBeNull();
  });

  it('cannot use an unmounted committed callback to run or cancel another operation', () => {
    const view = authority(operation);
    const previous = view.result.current.authority;
    view.unmount();
    expect(previous.capture()).toBeNull();
    expect(previous.canCancel()).toBe(false);
  });
});

describe('independent Pulsar raw workspace preservation', () => {
  it('renders defaults for all three uninitialized workflows without changing the project', () => {
    resetWorkspaceChanges();
    const before = workspaceSession();
    const view = renderHook(() => [usePulsarDraft('search'), usePulsarDraft('fold'), usePulsarDraft('phaseogram')]);
    expect(view.result.current.map((draft) => draft.text('outputName'))).toEqual(['pulsar_search', 'pulsar_fold', 'pulsar_phaseogram']);
    expect(workspaceSession()).toEqual(before);
    expect(getWorkspaceChanges()).toMatchObject({ dirty: false, pending: false });
  });

  it.each(operations)('retains malformed %s restored values and extension metadata until explicit repair', (operation) => {
    const key = PULSAR_DRAFT_KEYS[operation];
    const malformed = { ...PULSAR_DEFAULTS[operation], referenceTime: 59000, frequency: null, extension: { retained: ['timing advisory'] } };
    restoreWorkspaceSession({ version: 1, fields: { [key]: malformed } });
    resetWorkspaceChanges();
    const view = renderHook(() => usePulsarDraft(operation));
    expect(view.result.current.malformed).toBe(true);
    expect(view.result.current.text('referenceTime')).toBe('');
    expect(view.result.current.text('frequency')).toBe('');
    expect(workspaceSession().fields[key]).toEqual(malformed);
    expect(getWorkspaceChanges().dirty).toBe(false);
    act(() => view.result.current.update('referenceTime', '59000.0000000000001'));
    expect(workspaceSession().fields[key]).toEqual({ ...malformed, referenceTime: '59000.0000000000001' });
    expect(view.result.current.malformed).toBe(true);
    act(() => view.result.current.update('frequency', '1'));
    expect(view.result.current.malformed).toBe(false);
    expect(workspaceSession().fields[key]).toEqual({ ...malformed, referenceTime: '59000.0000000000001', frequency: '1' });
  });

  it('an edit in one workflow leaves the other two committed drafts and source authority current', () => {
    const search = authority('search');
    const folding = authority('fold');
    const phaseogram = authority('phaseogram');
    const oldSearch = search.result.current.authority.capture;
    const oldFold = folding.result.current.authority.capture;
    const oldPhaseogram = phaseogram.result.current.authority.capture;
    act(() => {
      search.result.current.draft.update('frequencyCount', '');
      expect(oldSearch()).toBeNull();
      expect(oldFold()).not.toBeNull();
      expect(oldPhaseogram()).not.toBeNull();
    });
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS.fold]).toEqual({ ...PULSAR_DEFAULTS.fold, selectedSource: sourceA });
    expect(workspaceSession().fields[PULSAR_DRAFT_KEYS.phaseogram]).toEqual({ ...PULSAR_DEFAULTS.phaseogram, selectedSource: sourceA });
  });
});
