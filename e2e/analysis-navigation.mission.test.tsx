import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { runBackgroundAnalysis } from '@/api/backgroundJobs';
import { analysisFailure } from '@/api/analysisFailure';
import { restoreAnalyses, savedAnalyses, type SavedAnalysis } from '@/api/projectResults';
import { restoreWorkspaceSession, useWorkspaceState } from '@/api/workspaceSession';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { BackendStatusProvider } from '@/context/BackendContext';
import { useUIStore } from '@/store/uiStore';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { analysisBackend, deferred, heldResponse, type Spectrum, type SpectrumResponse } from './analysisLifecycleSupport';

const LABEL = 'Navigation spectrum';
const backend = analysisBackend();
type Compute = () => Promise<SpectrumResponse>;

function Workbench({ compute }: { compute: Compute }) {
  const runner = useAnalysisRunner<Spectrum>(LABEL);
  const [draft, setDraft] = useWorkspaceState('navigation-spectrum:dt', '0.06250001');
  const warnings = [...new Set([...runner.warnings, ...(runner.result?.warnings ?? [])])];
  return (
    <section aria-label="Spectrum workbench">
      <Link to="/other">Leave spectrum</Link>
      <label>Draft time bin<input value={draft} onChange={(event) => setDraft(event.target.value)} /></label>
      <button disabled={!runner.backendAvailable} onClick={() => void runner.run(compute, { dt: draft, segment_size: 8.01 })}>Run spectrum</button>
      <button onClick={runner.reset}>Reset spectrum</button>
      <button disabled={runner.result === null || runner.resultStale}>Use stored result</button>
      <output aria-label="Run state">{runner.running ? 'running' : 'idle'}</output>
      <output aria-label="Result state">{runner.resultStatus}</output>
      <output aria-label="Result identity">{runner.resultIdentity?.resultId ?? 'none'}</output>
      <output aria-label="Original session">{runner.resultIdentity?.backendSessionId ?? 'none'}</output>
      <output aria-label="Original completion">{runner.resultIdentity?.completedAt ?? 'none'}</output>
      <output aria-label="Spectrum values">{JSON.stringify(runner.result?.dyn_ps ?? [])}</output>
      <output aria-label="Submitted inputs">{JSON.stringify(runner.resultInputs)}</output>
      <output aria-label="Frozen submitted inputs">{String(Object.isFrozen(runner.resultInputs))}</output>
      {runner.error ? <p role="alert">{runner.error}</p> : null}
      {warnings.map(warning => <p key={warning}>{warning}</p>)}
    </section>
  );
}

async function open(compute: Compute) {
  render(<BackendStatusProvider source={backend.source}>
    <MemoryRouter initialEntries={['/spectrum']}>
      <Routes>
        <Route path="/spectrum" element={<Workbench compute={compute} />} />
        <Route path="/other" element={<Link to="/spectrum">Return to spectrum</Link>} />
      </Routes>
    </MemoryRouter>
  </BackendStatusProvider>);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Run spectrum' })).toBeEnabled());
}

async function runSpectrum() { await userEvent.click(screen.getByRole('button', { name: 'Run spectrum' })); }
async function leave() {
  await userEvent.click(screen.getByRole('link', { name: 'Leave spectrum' }));
  expect(screen.queryByRole('region', { name: 'Spectrum workbench' })).not.toBeInTheDocument();
}
async function reopen() { await userEvent.click(screen.getByRole('link', { name: 'Return to spectrum' })); }
function display(response: SpectrumResponse) {
  expect(response.success).toBe(true);
  expect(screen.getByLabelText('Result identity')).toHaveTextContent(response.data!.result_id);
  expect(screen.getByLabelText('Original session')).toHaveTextContent(response.data!.backend_session_id);
  expect(screen.getByLabelText('Original completion')).toHaveTextContent(response.data!.created_at);
  expect(screen.getByLabelText('Spectrum values').textContent).toBe(JSON.stringify(response.data!.dyn_ps));
  for (const warning of response.warnings ?? []) expect(screen.getByText(warning)).toBeInTheDocument();
}
async function release(held: ReturnType<typeof heldResponse<SpectrumResponse>>) {
  const response = await held.received;
  await act(async () => held.release());
  return response;
}

beforeAll(async () => backend.start());
beforeEach(() => {
  restoreAnalyses({}); restoreWorkspaceSession();
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
});
afterEach(() => { cleanup(); restoreAnalyses({}); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

it('retains the measured result, frozen inputs, identity, and warnings without recomputing', async () => {
  let calls = 0;
  const received = deferred<SpectrumResponse>();
  await open(async () => { calls++; const response = await backend.spectrum(); received.resolve(response); return response; });
  await runSpectrum();
  const response = await received.promise;
  await waitFor(() => display(response));
  expect(getWorkspaceChanges().pending).toBe(false);
  fireEvent.change(screen.getByLabelText('Draft time bin'), { target: { value: 'incomplete draft' } });
  await leave(); await reopen();
  expect(calls).toBe(1);
  expect(screen.getByLabelText('Draft time bin')).toHaveValue('incomplete draft');
  expect(screen.getByLabelText('Submitted inputs').textContent).toBe('{"dt":"0.06250001","segment_size":8.01}');
  expect(screen.getByLabelText('Frozen submitted inputs')).toHaveTextContent('true');
  display(response);
  expect(screen.getByLabelText('Result state')).toHaveTextContent('current');
  expect(screen.getByRole('button', { name: 'Use stored result' })).toBeEnabled();
});

it('records a valid actual result completed while the page is unmounted', async () => {
  const held = heldResponse(() => backend.spectrum());
  let calls = 0;
  await open(() => { calls++; return held.run(); });
  await runSpectrum();
  expect(screen.getByLabelText('Run state')).toHaveTextContent('running');
  expect(getWorkspaceChanges().pending).toBe(true);
  await leave();
  expect(getWorkspaceChanges().pending).toBe(true);
  const response = await release(held);
  expect(getWorkspaceChanges().pending).toBe(false);
  expect(savedAnalyses()[LABEL].resultIdentity?.resultId).toBe(response.data!.result_id);
  await reopen(); display(response);
  expect(screen.getByLabelText('Run state')).toHaveTextContent('idle');
  expect(screen.getByLabelText('Result state')).toHaveTextContent('current');
  expect(calls).toBe(1);
});

it('rehydrates running state and receives the measured completion after returning', async () => {
  const held = heldResponse(() => backend.spectrum());
  let calls = 0;
  await open(() => { calls++; return held.run(); });
  await runSpectrum(); await leave(); await reopen();
  expect(screen.getByLabelText('Run state')).toHaveTextContent('running');
  expect(getWorkspaceChanges().pending).toBe(true);
  const response = await release(held);
  expect(getWorkspaceChanges().pending).toBe(false);
  display(response);
  expect(screen.getByLabelText('Run state')).toHaveTextContent('idle');
  expect(calls).toBe(1);
});

it('keeps the complete analysis pending between real POST and final job result delivery', async () => {
  const submitted = deferred<void>();
  const started = deferred<void>();
  const held = heldResponse(() => runBackgroundAnalysis<Spectrum>(async () => {
    const response = await backend.backgroundStart();
    expect(response.success).toBe(true);
    submitted.resolve();
    await started.promise;
    return response;
  }));
  await open(held.run);
  expect(getWorkspaceChanges().pending).toBe(false);
  await runSpectrum();
  expect(getWorkspaceChanges().pending).toBe(true);
  await leave();
  await submitted.promise;
  expect(getWorkspaceChanges().pending).toBe(true);
  await reopen();
  expect(screen.getByLabelText('Run state')).toHaveTextContent('running');
  started.resolve();
  const response = await held.received;
  expect(getWorkspaceChanges().pending).toBe(true);
  await release(held);
  display(response);
  expect(getWorkspaceChanges().pending).toBe(false);
}, 65000);

it('retains the prior result and real failed-run advisories without an off-page notification', async () => {
  const prior = deferred<SpectrumResponse>();
  const held = heldResponse(() => backend.conversionFailure());
  let calls = 0;
  await open(async () => {
    if (calls++ > 0) return held.run();
    const response = await backend.spectrum(); prior.resolve(response); return response;
  });
  await runSpectrum();
  const response = await prior.promise;
  await waitFor(() => display(response));
  await runSpectrum();
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
  await leave();
  expect(getWorkspaceChanges().pending).toBe(true);
  const failure = await release(held);
  expect(failure.success).toBe(false);
  expect(failure.warnings?.length).toBeGreaterThan(0);
  expect(getWorkspaceChanges().pending).toBe(false);
  expect(useUIStore.getState().notifications).toHaveLength(0);
  expect(savedAnalyses()[LABEL].warnings).toEqual(response.warnings);
  await reopen(); display(response);
  expect(screen.getByLabelText('Result state')).toHaveTextContent('previous');
  expect(screen.getByRole('alert')).toHaveTextContent(analysisFailure(failure));
  for (const warning of failure.warnings!) expect(screen.getByText(warning)).toBeInTheDocument();
});

it('keeps snapshots read-only after a real same-port restart and rejects old pending results', async () => {
  const prior = deferred<SpectrumResponse>();
  const held = heldResponse(() => backend.spectrum());
  const fresh = deferred<SpectrumResponse>();
  let calls = 0;
  await open(async () => {
    switch (calls++) {
      case 0: { const response = await backend.spectrum(); prior.resolve(response); return response; }
      case 1: return held.run();
      default: { const response = await backend.spectrum('exact'); fresh.resolve(response); return response; }
    }
  });
  await runSpectrum(); const response = await prior.promise; await waitFor(() => display(response));
  await runSpectrum(); await leave(); await held.received;
  expect(getWorkspaceChanges().pending).toBe(true);
  const port = backend.getPort();
  await act(async () => backend.restart());
  expect(backend.getPort()).toBe(port);
  expect(getWorkspaceChanges().pending).toBe(false);
  await release(held); await reopen(); display(response);
  expect(screen.getByLabelText('Result state')).toHaveTextContent('stale');
  expect(screen.getByRole('button', { name: 'Use stored result' })).toBeDisabled();
  await runSpectrum(); const next = await fresh.promise; await waitFor(() => display(next));
  expect(next.data!.backend_session_id).not.toBe(response.data!.backend_session_id);
  expect(screen.getByLabelText('Result state')).toHaveTextContent('current');
  expect(screen.getByRole('button', { name: 'Use stored result' })).toBeEnabled();
}, 65000);

it('rejects older actual completion after a newer request from the remounted page succeeds', async () => {
  const held = heldResponse(() => backend.spectrum());
  const newer = deferred<SpectrumResponse>();
  let calls = 0;
  await open(async () => {
    if (calls++ === 0) return held.run();
    const response = await backend.spectrum('exact'); newer.resolve(response); return response;
  });
  await runSpectrum(); await leave(); await reopen(); await runSpectrum();
  const response = await newer.promise; await waitFor(() => display(response));
  expect(getWorkspaceChanges().pending).toBe(false);
  await release(held); display(response);
  expect(getWorkspaceChanges().pending).toBe(false);
  expect(savedAnalyses()[LABEL].resultIdentity?.resultId).toBe(response.data!.result_id);
});

it('does not resurrect actual pending work after reset', async () => {
  const held = heldResponse(() => backend.spectrum());
  await open(held.run); await runSpectrum(); await leave(); await reopen();
  expect(getWorkspaceChanges().pending).toBe(true);
  await userEvent.click(screen.getByRole('button', { name: 'Reset spectrum' }));
  expect(getWorkspaceChanges().pending).toBe(false);
  await release(held);
  expect(screen.getByLabelText('Result identity')).toHaveTextContent('none');
  expect(screen.getByLabelText('Result state')).toHaveTextContent('empty');
  expect(screen.getByLabelText('Run state')).toHaveTextContent('idle');
  expect(savedAnalyses()[LABEL]).toBeUndefined();
});

it('preserves a real prior-session project snapshot when an off-page request completes', async () => {
  // Capture an actual stored scientific result before changing sessions.
  const initial = deferred<SpectrumResponse>();
  await open(async () => { const response = await backend.spectrum(); initial.resolve(response); return response; });
  await runSpectrum(); const response = await initial.promise; await waitFor(() => display(response));
  const saved: SavedAnalysis = structuredClone(savedAnalyses()[LABEL]);
  cleanup(); await backend.restart(); restoreAnalyses({});
  const held = heldResponse(() => backend.spectrum('exact'));
  await open(held.run); await runSpectrum(); await leave();
  await held.received;
  expect(getWorkspaceChanges().pending).toBe(true);
  act(() => restoreAnalyses({ [LABEL]: saved }));
  expect(getWorkspaceChanges().pending).toBe(false);
  await release(held); await reopen(); display(response);
  expect(screen.getByLabelText('Result state')).toHaveTextContent('stale');
  expect(screen.getByRole('button', { name: 'Use stored result' })).toBeDisabled();
}, 65000);
