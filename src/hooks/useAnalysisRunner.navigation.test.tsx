import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiResponse } from '@/api/client';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { restoreAnalyses, savedAnalyses, type SavedAnalysis } from '@/api/projectResults';
import { useWorkspaceState } from '@/api/workspaceSession';
import { beginWorkspaceRequest, getWorkspaceChanges } from '@/api/workspaceChanges';
import { BackendContext } from '@/context/BackendContext';
import { useUIStore } from '@/store/uiStore';
import { useAnalysisRunner } from './useAnalysisRunner';
import type { BackendState } from './useBackendStatus';

const LABEL = 'Navigation spectrum';

interface SpectrumResult {
  result_id: string;
  backend_session_id: string;
  created_at: string;
  name: string;
  power: number[];
  warnings: string[];
}

function response(resultId: string, power = [2, 4]): ApiResponse<SpectrumResult> {
  return {
    success: true,
    data: {
      result_id: resultId,
      backend_session_id: 'original-scientific-session',
      created_at: '2026-11-12T10:00:00Z',
      name: 'stored spectrum',
      power,
      warnings: ['Recorded scientific advisory.'],
    },
    message: 'Computed',
    error: null,
    warnings: ['Recorded scientific advisory.', 'Response-only advisory.'],
  };
}

function deferredResponse() {
  let resolve!: (value: ApiResponse<SpectrumResult>) => void;
  const promise = new Promise<ApiResponse<SpectrumResult>>((complete) => { resolve = complete; });
  return { promise, resolve };
}

function readyBackend(generation: number): BackendState {
  return { generation, isReady: true, phase: 'ready', port: 50001, error: null };
}

type Compute = () => Promise<ApiResponse<SpectrumResult>>;

function Workbench({ compute }: { compute: Compute }) {
  const runner = useAnalysisRunner<SpectrumResult>(LABEL);
  const [draft, setDraft] = useWorkspaceState('navigation-spectrum:dt', '0.125');
  const warnings = [...new Set([...runner.warnings, ...(runner.result?.warnings ?? [])])];
  return (
    <section aria-label="Spectrum workbench">
      <Link to="/other">Leave spectrum</Link>
      <label>
        Draft time bin
        <input value={draft} onChange={(event) => setDraft(event.target.value)} />
      </label>
      <button onClick={() => void runner.run(compute, { dt: draft, band: [2, 10] })}>Run spectrum</button>
      <button onClick={runner.reset}>Reset spectrum</button>
      <button disabled={runner.result === null || runner.resultStale}>Use stored result</button>
      <output aria-label="Run state">{runner.running ? 'running' : 'idle'}</output>
      <output aria-label="Result state">{runner.resultStatus}</output>
      <output aria-label="Result identity">{runner.resultIdentity?.resultId ?? 'none'}</output>
      <output aria-label="Original session">{runner.resultIdentity?.backendSessionId ?? 'none'}</output>
      <output aria-label="Original completion">{runner.resultIdentity?.completedAt ?? 'none'}</output>
      <output aria-label="Spectrum values">{JSON.stringify(runner.result?.power ?? [])}</output>
      <output aria-label="Submitted inputs">{JSON.stringify(runner.resultInputs)}</output>
      <output aria-label="Frozen submitted inputs">{String(Object.isFrozen(runner.resultInputs))}</output>
      {runner.error ? <p role="alert">{runner.error}</p> : null}
      {warnings.map((warning) => <p key={warning}>{warning}</p>)}
    </section>
  );
}

function Application({ backend, compute }: { backend: BackendState; compute: Compute }) {
  return (
    <BackendContext.Provider value={backend}>
      <MemoryRouter initialEntries={['/spectrum']}>
        <Routes>
          <Route path="/spectrum" element={<Workbench compute={compute} />} />
          <Route path="/other" element={<Link to="/spectrum">Return to spectrum</Link>} />
        </Routes>
      </MemoryRouter>
    </BackendContext.Provider>
  );
}

async function leaveSpectrum() {
  await userEvent.click(screen.getByRole('link', { name: 'Leave spectrum' }));
  expect(screen.queryByRole('region', { name: 'Spectrum workbench' })).not.toBeInTheDocument();
}

async function returnToSpectrum() {
  await userEvent.click(screen.getByRole('link', { name: 'Return to spectrum' }));
  expect(screen.getByRole('region', { name: 'Spectrum workbench' })).toBeInTheDocument();
}

describe('analysis continuity across real route navigation', () => {
  beforeEach(() => {
    publishBackendEpoch(1, true);
    restoreAnalyses({});
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
  });

  afterEach(() => {
    cleanup();
    restoreAnalyses({});
    publishBackendEpoch(null, true);
  });

  it('retains a successful result, frozen inputs, identities and warnings without recomputing', async () => {
    const compute = vi.fn(async () => response('first-result'));
    render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await waitFor(() => expect(screen.getByLabelText('Result identity')).toHaveTextContent('first-result'));
    expect(getWorkspaceChanges().pending).toBe(false);
    fireEvent.change(screen.getByLabelText('Draft time bin'), { target: { value: 'incomplete draft' } });
    await leaveSpectrum();
    await returnToSpectrum();

    expect(compute).toHaveBeenCalledOnce();
    expect(screen.getByLabelText('Draft time bin')).toHaveValue('incomplete draft');
    expect(screen.getByLabelText('Submitted inputs')).toHaveTextContent('{"dt":"0.125","band":[2,10]}');
    expect(screen.getByLabelText('Frozen submitted inputs')).toHaveTextContent('true');
    expect(screen.getByLabelText('Original session')).toHaveTextContent('original-scientific-session');
    expect(screen.getByLabelText('Original completion')).toHaveTextContent('2026-11-12T10:00:00Z');
    expect(screen.getByLabelText('Spectrum values')).toHaveTextContent('[2,4]');
    expect(screen.getByLabelText('Result state')).toHaveTextContent('current');
    expect(screen.getByText('Recorded scientific advisory.')).toBeInTheDocument();
    expect(screen.getByText('Response-only advisory.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Use stored result' })).toBeEnabled();
  });

  it('records a valid pending result completed while its page is unmounted', async () => {
    const pending = deferredResponse();
    const compute = vi.fn(() => pending.promise);
    render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    expect(screen.getByLabelText('Run state')).toHaveTextContent('running');
    expect(getWorkspaceChanges().pending).toBe(true);
    await leaveSpectrum();
    expect(getWorkspaceChanges().pending).toBe(true);
    await act(async () => { pending.resolve(response('completed-off-page', [3, 6])); await pending.promise; });
    expect(getWorkspaceChanges().pending).toBe(false);
    expect(savedAnalyses()[LABEL].resultIdentity?.resultId).toBe('completed-off-page');
    await returnToSpectrum();
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('completed-off-page');
    expect(screen.getByLabelText('Spectrum values')).toHaveTextContent('[3,6]');
    expect(screen.getByLabelText('Run state')).toHaveTextContent('idle');
    expect(screen.getByLabelText('Result state')).toHaveTextContent('current');
    expect(compute).toHaveBeenCalledOnce();
  });

  it('rehydrates running state and receives completion after returning before a pending run finishes', async () => {
    const pending = deferredResponse();
    const compute = vi.fn(() => pending.promise);
    render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await leaveSpectrum();
    await returnToSpectrum();
    expect(screen.getByLabelText('Run state')).toHaveTextContent('running');
    expect(getWorkspaceChanges().pending).toBe(true);
    await act(async () => { pending.resolve(response('shared-completion')); await pending.promise; });
    expect(getWorkspaceChanges().pending).toBe(false);
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('shared-completion');
    expect(screen.getByLabelText('Run state')).toHaveTextContent('idle');
    expect(compute).toHaveBeenCalledOnce();
  });

  it('keeps the complete analysis pending between background submission and deferred final-result retrieval', async () => {
    let finishSubmission!: () => void;
    const submitted = new Promise<void>((complete) => { finishSubmission = complete; });
    const finalResult = deferredResponse();
    let submissionFinished = false;
    const compute = vi.fn(async () => {
      // This short lease represents only the network POST. The runner must
      // independently retain its own lease throughout the background job.
      const releaseSubmission = beginWorkspaceRequest(captureBackendEpoch().version);
      try {
        await submitted;
      } finally {
        releaseSubmission();
        submissionFinished = true;
      }
      return finalResult.promise;
    });
    render(<Application backend={readyBackend(1)} compute={compute} />);
    expect(getWorkspaceChanges().pending).toBe(false);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    expect(getWorkspaceChanges().pending).toBe(true);
    await leaveSpectrum();
    await act(async () => { finishSubmission(); await submitted; });
    expect(submissionFinished).toBe(true);
    expect(getWorkspaceChanges().pending).toBe(true);
    await returnToSpectrum();
    expect(screen.getByLabelText('Run state')).toHaveTextContent('running');
    expect(getWorkspaceChanges().pending).toBe(true);
    await act(async () => { finalResult.resolve(response('completed-background-job')); await finalResult.promise; });
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('completed-background-job');
    expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('retains the prior result and failed-run advisories without an off-page notification', async () => {
    const pending = deferredResponse();
    const compute = vi.fn<Compute>()
      .mockResolvedValueOnce(response('retained-result'))
      .mockImplementationOnce(() => pending.promise);
    render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
    await leaveSpectrum();
    expect(getWorkspaceChanges().pending).toBe(true);
    await act(async () => {
      pending.resolve({
        success: false, data: null, message: 'No usable segments.', error: null,
        warnings: ['The new selection omitted all complete segments.'],
      });
      await pending.promise;
    });
    expect(getWorkspaceChanges().pending).toBe(false);
    expect(useUIStore.getState().notifications).toHaveLength(0);
    expect(savedAnalyses()[LABEL].warnings).not.toContain('The new selection omitted all complete segments.');
    await returnToSpectrum();
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('retained-result');
    expect(screen.getByLabelText('Result state')).toHaveTextContent('previous');
    expect(screen.getByRole('alert')).toHaveTextContent('No usable segments.');
    expect(screen.getByText('Recorded scientific advisory.')).toBeInTheDocument();
    expect(screen.getByText('Response-only advisory.')).toBeInTheDocument();
    expect(screen.getByText('The new selection omitted all complete segments.')).toBeInTheDocument();
  });

  it('keeps snapshots read-only after a same-port restart and rejects the old pending response', async () => {
    const pending = deferredResponse();
    const compute = vi.fn<Compute>()
      .mockResolvedValueOnce(response('before-restart'))
      .mockImplementationOnce(() => pending.promise)
      .mockResolvedValueOnce(response('fresh-generation', [8, 16]));
    const view = render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await leaveSpectrum();
    expect(getWorkspaceChanges().pending).toBe(true);
    act(() => {
      publishBackendEpoch(2, false);
      publishBackendEpoch(2, true);
      view.rerender(<Application backend={readyBackend(2)} compute={compute} />);
    });
    expect(getWorkspaceChanges().pending).toBe(false);
    await act(async () => { pending.resolve(response('obsolete-completion', [99, 99])); await pending.promise; });
    await returnToSpectrum();
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('before-restart');
    expect(screen.getByLabelText('Spectrum values')).toHaveTextContent('[2,4]');
    expect(screen.getByLabelText('Result state')).toHaveTextContent('stale');
    expect(screen.getByLabelText('Run state')).toHaveTextContent('idle');
    expect(screen.getByRole('button', { name: 'Use stored result' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('fresh-generation');
    expect(screen.getByLabelText('Result state')).toHaveTextContent('current');
    expect(screen.getByRole('button', { name: 'Use stored result' })).toBeEnabled();
  });

  it('rejects an older pending completion after a newer request from the remounted page succeeds', async () => {
    const pending = deferredResponse();
    const compute = vi.fn<Compute>()
      .mockImplementationOnce(() => pending.promise)
      .mockResolvedValueOnce(response('newer-result', [5, 10]));
    render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await leaveSpectrum();
    await returnToSpectrum();
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    expect(getWorkspaceChanges().pending).toBe(false);
    await act(async () => { pending.resolve(response('older-result', [99, 99])); await pending.promise; });
    expect(getWorkspaceChanges().pending).toBe(false);
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('newer-result');
    expect(screen.getByLabelText('Spectrum values')).toHaveTextContent('[5,10]');
    expect(savedAnalyses()[LABEL].resultIdentity?.resultId).toBe('newer-result');
  });

  it('does not resurrect pending work after an explicit reset', async () => {
    const pending = deferredResponse();
    const compute = vi.fn(() => pending.promise);
    render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await leaveSpectrum();
    await returnToSpectrum();
    expect(getWorkspaceChanges().pending).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Reset spectrum' }));
    expect(getWorkspaceChanges().pending).toBe(false);
    await act(async () => { pending.resolve(response('after-reset')); await pending.promise; });
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('none');
    expect(screen.getByLabelText('Result state')).toHaveTextContent('empty');
    expect(screen.getByLabelText('Run state')).toHaveTextContent('idle');
    expect(savedAnalyses()[LABEL]).toBeUndefined();
  });

  it('preserves a restored project snapshot when an older off-page request completes', async () => {
    const pending = deferredResponse();
    const compute = vi.fn(() => pending.promise);
    render(<Application backend={readyBackend(1)} compute={compute} />);
    await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' }));
    await leaveSpectrum();
    expect(getWorkspaceChanges().pending).toBe(true);
    const saved: SavedAnalysis = {
      result: response('project-result', [7, 14]).data,
      resultInputs: { dt: '0.5', band: [1, 5] },
      resultIdentity: {
        resultId: 'project-result', backendGeneration: 8,
        backendSessionId: 'saved-scientific-session', completedAt: 'saved-completion-time',
      },
      warnings: ['Project advisory.'], stale: false,
    };
    act(() => restoreAnalyses({ [LABEL]: saved }));
    expect(getWorkspaceChanges().pending).toBe(false);
    await act(async () => { pending.resolve(response('obsolete-before-open', [99, 99])); await pending.promise; });
    await returnToSpectrum();
    expect(screen.getByLabelText('Result identity')).toHaveTextContent('project-result');
    expect(screen.getByLabelText('Original session')).toHaveTextContent('saved-scientific-session');
    expect(screen.getByLabelText('Original completion')).toHaveTextContent('saved-completion-time');
    expect(screen.getByLabelText('Spectrum values')).toHaveTextContent('[7,14]');
    expect(screen.getByLabelText('Result state')).toHaveTextContent('stale');
    expect(screen.getByRole('button', { name: 'Use stored result' })).toBeDisabled();
    expect(screen.getByText('Project advisory.')).toBeInTheDocument();
    expect(compute).toHaveBeenCalledOnce();
  });
});
