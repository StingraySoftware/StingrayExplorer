import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiResponse } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { OBSERVATION_DRAFT_KEY, RECOVERY_DRAFT_KEY } from '@/api/simulatorDraft';
import { OBSERVATION_ANALYSIS_LABEL, RECOVERY_ANALYSIS_LABEL } from '@/api/simulatorSession';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges, markWorkspaceRestored } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import type { InjectionRecoveryView, ObservationInput, SimulatedObservationView } from '@/types/simulator';
import SimulatorWorkbench from './SimulatorWorkbench';
import {
  deferred, firstGeneratedObservationId, firstRecoveryId, jsonResponse, observationA, observationB,
  observationView, recoveryView, response, secondGeneratedObservationId, secondRecoveryId,
} from './simulatorTestFixtures';

vi.mock('@/components/plots/PlotlyChart', () => ({
  default: ({ data, layout }: { data: unknown; layout?: unknown }) => <output aria-label="Rendered simulator plot">{JSON.stringify({ data, layout })}</output>,
}));

type Operation = 'generation' | 'recovery';
type ResultData = SimulatedObservationView | InjectionRecoveryView;
const operations: Operation[] = ['generation', 'recovery'];
const labels = {
  generation: { tab: 'Generate observation', submit: 'Generate observation', cancel: 'Cancel generation', output: 'Store observation as', seed: 'Observation seed', region: 'Simulated observation result', analysis: OBSERVATION_ANALYSIS_LABEL, draft: OBSERVATION_DRAFT_KEY, id: firstGeneratedObservationId },
  recovery: { tab: 'Injection recovery', submit: 'Run injection recovery', cancel: 'Cancel recovery', output: 'Store recovery as', seed: 'Recovery seed', region: 'Injection recovery result', analysis: RECOVERY_ANALYSIS_LABEL, draft: RECOVERY_DRAFT_KEY, id: firstRecoveryId },
};
const clients: QueryClient[] = [];
let catalog: ObservationInput[];
let submitted: Record<Operation, Array<Record<string, unknown>>>;
let results: Record<Operation, Array<Promise<ApiResponse<ResultData>>>>;
let resultRequests: Record<Operation, number>;
let statuses: Map<string, 'running' | 'completed' | 'cancelled'>;
let nextStatus: 'running' | 'completed';
let cancellations: string[];
let unexpectedRequests: string[];

const resultFor = (operation: Operation, id = labels[operation].id): ResultData => operation === 'generation' ? observationView(id) : recoveryView(id);
const stored = (operation: Operation) => savedAnalyses()[labels[operation].analysis];
const runButton = (operation: Operation) => screen.getByRole('button', { name: new RegExp(`^${labels[operation].submit}$`) });

function Application() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } }); clients.push(client);
  return <QueryClientProvider client={client}>
    <BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}>
      <MemoryRouter initialEntries={['/simulator']}><Routes>
        <Route path="/simulator" element={<><Link to="/other">Leave simulator</Link><SimulatorWorkbench /></>} />
        <Route path="/other" element={<Link to="/simulator">Return to simulator</Link>} />
      </Routes></MemoryRouter>
    </BackendContext.Provider>
  </QueryClientProvider>;
}

async function tab(operation: Operation) { await userEvent.click(screen.getByRole('tab', { name: labels[operation].tab })); }
async function chooseObservation(name = observationA.name) {
  await userEvent.click(await screen.findByRole('combobox', { name: 'Stored observation' }));
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name}(?:\\s|$)`) }));
}
async function configure(operation: Operation) {
  await tab(operation);
  if (operation === 'recovery') await chooseObservation();
  fireEvent.change(screen.getByLabelText(labels[operation].output), { target: { value: operation === 'generation' ? 'recorded-observation' : 'recorded-recovery' } });
  fireEvent.change(screen.getByLabelText(labels[operation].seed), { target: { value: operation === 'generation' ? '41' : '42' } });
  await waitFor(() => expect(runButton(operation)).toBeEnabled());
}
async function begin(operation: Operation) {
  await configure(operation); await userEvent.click(runButton(operation));
  await waitFor(() => expect(submitted[operation]).toHaveLength(1));
}
async function settle(pending: ReturnType<typeof deferred<ApiResponse<ResultData>>>, value: ApiResponse<ResultData>, allFinished = true) {
  await act(async () => { pending.resolve(value); await pending.promise; });
  if (allFinished) await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
}
function restoreOne(operation: Operation, value = resultFor(operation)) {
  restoreAnalyses({ [labels[operation].analysis]: {
    result: value, resultInputs: value.settings.requested,
    resultIdentity: { resultId: value.result_id, backendSessionId: value.backend_session_id, backendGeneration: 1, completedAt: value.created_at },
    warnings: ['Saved simulator response advisory.'], stale: true,
  } });
}

beforeEach(() => {
  publishBackendEpoch(1, true); catalog = structuredClone([observationA, observationB]);
  submitted = { generation: [], recovery: [] }; results = { generation: [], recovery: [] }; resultRequests = { generation: 0, recovery: 0 };
  statuses = new Map(); nextStatus = 'completed'; cancellations = []; unexpectedRequests = [];
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    if (path === '/api/simulator/observations') return jsonResponse(response(catalog));
    if (path === '/api/simulator/generate' || path === '/api/simulator/recover') {
      const operation: Operation = path.endsWith('/generate') ? 'generation' : 'recovery';
      submitted[operation].push(JSON.parse(String(options?.body)) as Record<string, unknown>);
      const id = `sim-${operation}-${submitted[operation].length}`; statuses.set(id, nextStatus);
      return jsonResponse(response({ job_id: id }));
    }
    const match = path.match(/^\/api\/jobs\/(sim-(generation|recovery)-\d+)(?:\/(cancel|result))?$/);
    if (match) {
      const [, id, kind, action] = match; const operation = kind as Operation;
      if (action === 'cancel') { statuses.set(id, 'cancelled'); cancellations.push(id); return jsonResponse(response({ id, status: 'cancelled' })); }
      if (action === 'result') {
        const pending = results[operation][resultRequests[operation]++];
        if (!pending) throw new Error(`No controlled ${operation} result queued`);
        return jsonResponse(await pending);
      }
      return jsonResponse(response({ id, type: 'analysis', status: statuses.get(id), progress: 0.5,
        progress_message: `Running ${operation}`, total_items: 1, completed_items: 0,
        created_at: '2026-11-16T10:00:00.000Z', started_at: null, completed_at: null,
        result: null, error: null, display_name: operation, partial_count: 0 }));
    }
    unexpectedRequests.push(path); throw new Error(`Unexpected request: ${path}`);
  }));
});
afterEach(() => {
  expect(unexpectedRequests).toEqual([]); cleanup();
  for (const client of clients.splice(0)) client.clear();
  vi.unstubAllGlobals(); restoreAnalyses({}); publishBackendEpoch(null, true);
});

describe.each(operations)('%s simulator request authority and continuity', (operation) => {
  it('rejects an old completion after a same-generation backend restart', async () => {
    const pending = deferred<ApiResponse<ResultData>>(); results[operation].push(pending.promise);
    render(<Application />); await begin(operation);
    act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); });
    await settle(pending, response(resultFor(operation)));
    expect(stored(operation)).toBeUndefined();
  });

  it('does not start from the old valid DOM before a backend transition commits', async () => {
    render(<Application />); await configure(operation); const oldButton = runButton(operation);
    act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); fireEvent.click(oldButton); });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted[operation]).toHaveLength(0); expect(resultRequests[operation]).toBe(0); expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('does not acquire restored project authority from an old committed form', async () => {
    render(<Application />); await configure(operation); const oldButton = runButton(operation);
    const restored = resultFor(operation, operation === 'generation' ? secondGeneratedObservationId : secondRecoveryId);
    act(() => {
      restoreOne(operation, restored);
      expect(screen.queryByText(`Result ID: ${restored.result_id}`, { exact: true })).not.toBeInTheDocument();
      expect(oldButton).toBeEnabled(); fireEvent.click(oldButton);
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted[operation]).toHaveLength(0); expect(resultRequests[operation]).toBe(0);
    expect(stored(operation).resultIdentity?.resultId).toBe(restored.result_id); expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('rejects the old enabled callback after an external invalid draft update before commit', async () => {
    render(<Application />); await configure(operation); const oldButton = runButton(operation);
    const key = labels[operation].draft; const saved = workspaceSession().fields[key] as Record<string, unknown>;
    const field = operation === 'generation' ? 'duration' : 'calibrationTrials';
    const label = operation === 'generation' ? 'Duration (s)' : 'Calibration trials';
    act(() => {
      setWorkspaceFields({ [key]: { ...saved, [field]: operation === 'generation' ? '0' : '31' } });
      expect(screen.getByLabelText(label)).toHaveValue('64'); expect(oldButton).toBeEnabled(); fireEvent.click(oldButton);
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted[operation]).toHaveLength(0); expect(resultRequests[operation]).toBe(0); expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('finishes away from the route while preserving a distinct unsent draft', async () => {
    const pending = deferred<ApiResponse<ResultData>>(); results[operation].push(pending.promise);
    render(<Application />); await begin(operation);
    fireEvent.change(screen.getByLabelText(labels[operation].output), { target: { value: 'unsent-next-calculation' } });
    fireEvent.change(screen.getByLabelText(labels[operation].seed), { target: { value: '101' } });
    await userEvent.click(screen.getByRole('link', { name: 'Leave simulator' }));
    expect(getWorkspaceChanges().pending).toBe(true); await settle(pending, response(resultFor(operation)));
    expect(stored(operation).resultIdentity?.resultId).toBe(labels[operation].id);
    expect(stored(operation).resultInputs?.seed).toBe(operation === 'generation' ? 41 : 42);
    await userEvent.click(screen.getByRole('link', { name: 'Return to simulator' }));
    expect(await screen.findByText(`Result ID: ${labels[operation].id}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByLabelText(labels[operation].output)).toHaveValue('unsent-next-calculation');
    expect(screen.getByLabelText(labels[operation].seed)).toHaveValue('101'); expect(submitted[operation]).toHaveLength(1);
  });

  it('keeps its last result and submitted metadata after a later failure', async () => {
    results[operation].push(Promise.resolve(response(resultFor(operation)))); render(<Application />); await begin(operation);
    await screen.findByText(`Result ID: ${labels[operation].id}`, { exact: true }); const oldInputs = structuredClone(stored(operation).resultInputs);
    results[operation].push(Promise.resolve({ success: false, data: null, message: 'The scientific worker refused the next calculation.', error: null, warnings: ['New scientific refusal advisory.'] }));
    fireEvent.change(screen.getByLabelText(labels[operation].output), { target: { value: 'failed-next-calculation' } });
    await userEvent.click(runButton(operation)); await screen.findByText('The scientific worker refused the next calculation.');
    expect(screen.getByText(`Result ID: ${labels[operation].id}`, { exact: true })).toBeInTheDocument();
    expect(stored(operation).resultInputs).toEqual(oldInputs); expect(screen.getByText('New scientific refusal advisory.')).toBeInTheDocument();
  });

  it('cancels only its tracked worker and preserves the previous result', async () => {
    results[operation].push(Promise.resolve(response(resultFor(operation)))); render(<Application />); await begin(operation);
    await screen.findByText(`Result ID: ${labels[operation].id}`, { exact: true }); nextStatus = 'running';
    fireEvent.change(screen.getByLabelText(labels[operation].output), { target: { value: 'cancelled-next-calculation' } });
    await userEvent.click(runButton(operation)); await userEvent.click(await screen.findByRole('button', { name: labels[operation].cancel }));
    await screen.findByText('The background analysis was cancelled');
    expect(cancellations).toEqual([`sim-${operation}-2`]); expect(resultRequests[operation]).toBe(1);
    expect(stored(operation).resultIdentity?.resultId).toBe(labels[operation].id);
  });

  it('restores a read-only result without recalculation and fences an older pending completion', async () => {
    const pending = deferred<ApiResponse<ResultData>>(); results[operation].push(pending.promise);
    render(<Application />); await begin(operation);
    const saved = resultFor(operation, operation === 'generation' ? secondGeneratedObservationId : secondRecoveryId);
    act(() => restoreOne(operation, saved)); await settle(pending, response(resultFor(operation)));
    expect(await screen.findByText(`Result ID: ${saved.result_id}`, { exact: true })).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: labels[operation].region })).getByText(/Read-only/)).toBeInTheDocument();
    expect(stored(operation).resultIdentity?.resultId).toBe(saved.result_id); expect(submitted[operation]).toHaveLength(1);
  });

  it('qualifies a historical preview without allowing its metadata to claim complete verified results', async () => {
    const saved = resultFor(operation); saved.display.full_record_verified = false; saved.display.export_full_product_available = false;
    restoreOne(operation, saved); render(<Application />); await tab(operation);
    const region = await screen.findByRole('region', { name: labels[operation].region });
    expect(within(region).getAllByText(/Historical.*preview/i).length).toBeGreaterThan(0);
    expect(within(region).getByText(/Only a display snapshot/)).toBeInTheDocument();
    if (operation === 'recovery') {
      expect(within(region).getByText('Qualified recovery experiment')).toBeInTheDocument();
      expect(within(region).queryByText('Complete recovery experiment')).not.toBeInTheDocument();
      expect(within(region).getByRole('table', { name: 'Recovery outcome summaries' })).toHaveTextContent('Unverified historical estimate');
    }
    expect(submitted[operation]).toHaveLength(0); expect(resultRequests[operation]).toBe(0);
  });
});

describe('simulator parent identities and two-tab independence', () => {
  it('fences an old recovery completion after changing the observation away and back', async () => {
    const pending = deferred<ApiResponse<ResultData>>(); results.recovery.push(pending.promise);
    render(<Application />); await begin('recovery'); await chooseObservation(observationB.name); await chooseObservation(observationA.name);
    await settle(pending, response(recoveryView())); expect(stored('recovery')).toBeUndefined();
  });

  it.each(['result_id', 'backend_session_id', 'name'] as const)('rejects a returned recovery with a mismatched parent %s', async (field) => {
    const pending = deferred<ApiResponse<ResultData>>(); results.recovery.push(pending.promise);
    render(<Application />); await begin('recovery'); const wrong = recoveryView(); wrong.parent_observation[field] = 'different-parent';
    await settle(pending, response(wrong)); expect(stored('recovery')).toBeUndefined();
  });

  it.each(['result_id', 'backend_session_id'] as const)('invalidates a pending recovery after refresh discovers a same-name parent %s replacement', async (field) => {
    const pending = deferred<ApiResponse<ResultData>>(); results.recovery.push(pending.promise);
    render(<Application />); await begin('recovery'); catalog = catalog.map((item) => item.name === observationA.name ? { ...item, [field]: 'replacement-identity' } : item);
    await userEvent.click(screen.getByRole('button', { name: 'Refresh observations' }));
    await screen.findByText(/Saved observation unavailable/); await settle(pending, response(recoveryView()));
    expect(stored('recovery')).toBeUndefined();
  });

  it.each(['name', 'seed'] as const)('rejects a generation response belonging to a different submitted %s', async (field) => {
    const pending = deferred<ApiResponse<ResultData>>(); results.generation.push(pending.promise);
    render(<Application />); await begin('generation'); const wrong = observationView();
    if (field === 'name') wrong.name = 'different-observation'; else wrong.settings.requested.seed = 999;
    await settle(pending, response(wrong)); expect(stored('generation')).toBeUndefined();
  });

  it('completes generation while its tab is away without replacing an explicit recovery selection', async () => {
    const pending = deferred<ApiResponse<ResultData>>(); results.generation.push(pending.promise);
    render(<Application />); await begin('generation'); await tab('recovery'); await chooseObservation(observationB.name);
    await settle(pending, response(observationView()));
    expect(stored('generation').resultIdentity?.resultId).toBe(firstGeneratedObservationId);
    expect(screen.getByRole('combobox', { name: 'Stored observation' })).toHaveTextContent(observationB.name);
    await tab('generation'); expect(await screen.findByText(`Result ID: ${firstGeneratedObservationId}`, { exact: true })).toBeInTheDocument();
    expect(submitted.generation).toHaveLength(1); expect(submitted.recovery).toHaveLength(0);
  });

  it('keeps concurrent generation and recovery request ownership independent', async () => {
    const generation = deferred<ApiResponse<ResultData>>(); const recovery = deferred<ApiResponse<ResultData>>();
    results.generation.push(generation.promise); results.recovery.push(recovery.promise);
    render(<Application />); await begin('generation'); await begin('recovery');
    await settle(recovery, response(recoveryView()), false);
    await waitFor(() => expect(stored('recovery')?.resultIdentity?.resultId).toBe(firstRecoveryId));
    expect(getWorkspaceChanges().pending).toBe(true); expect(stored('generation')).toBeUndefined();
    await settle(generation, response(observationView()));
    expect(stored('generation').resultIdentity?.resultId).toBe(firstGeneratedObservationId);
    expect(stored('recovery').resultIdentity?.resultId).toBe(firstRecoveryId);
    expect(submitted.generation).toHaveLength(1); expect(submitted.recovery).toHaveLength(1);
  });
});

describe('simulator scientific result presentation', () => {
  it('keeps both reopened results clean when switching workflows and marks a real unsent draft edit', async () => {
    restoreAnalyses(Object.fromEntries(operations.map((operation) => {
      const result = resultFor(operation);
      return [labels[operation].analysis, {
        result, resultInputs: result.settings.requested,
        resultIdentity: { resultId: result.result_id, backendSessionId: result.backend_session_id, backendGeneration: 1, completedAt: result.created_at },
        warnings: [], stale: true,
      }];
    })));
    restoreWorkspaceSession({ version: 1, fields: { 'Simulator:activeTab': 0 }, path: '/simulator' });
    markWorkspaceRestored();
    render(<Application />);
    expect(await screen.findByText(`Result ID: ${firstGeneratedObservationId}`, { exact: true })).toBeInTheDocument();
    expect(getWorkspaceChanges().dirty).toBe(false);
    await tab('recovery');
    expect(await screen.findByText(`Result ID: ${firstRecoveryId}`, { exact: true })).toBeInTheDocument();
    expect(getWorkspaceChanges().dirty).toBe(false);
    await tab('generation');
    expect(await screen.findByText(`Result ID: ${firstGeneratedObservationId}`, { exact: true })).toBeInTheDocument();
    expect(getWorkspaceChanges().dirty).toBe(false);
    expect(submitted.generation).toHaveLength(0); expect(submitted.recovery).toHaveLength(0);
    fireEvent.change(screen.getByLabelText('Observation seed'), { target: { value: '101' } });
    expect(getWorkspaceChanges().dirty).toBe(true);
    expect(stored('generation').resultIdentity?.resultId).toBe(firstGeneratedObservationId);
    expect(stored('recovery').resultIdentity?.resultId).toBe(firstRecoveryId);
  });

  it('renders the full recovery frequency count from its declared projection fields without generation aliases', async () => {
    const saved = recoveryView();
    expect(saved.display).toMatchObject({ original_frequency_bins: 113, frequency_indices: [0, 32, 64, 112] });
    expect(saved.display).not.toHaveProperty('original_psd_bins');
    expect(saved.display).not.toHaveProperty('psd_frequency_indices');
    restoreOne('recovery', saved); render(<Application />); await tab('recovery');
    const projection = await screen.findByText(/Display projection:/);
    expect(projection).toHaveTextContent('8 of 160 trials');
    expect(projection).toHaveTextContent('4 of 4,096 time bins');
    expect(projection).toHaveTextContent('4 of 113 frequency bins');
    expect(submitted.recovery).toHaveLength(0);
  });

  it('preserves valid zero counts and an unavailable PSD without inventing a spectrum', async () => {
    const saved = observationView(); saved.counts = [0, 0, 0, 0];
    saved.diagnostics.realized_full_counts = 0; saved.diagnostics.realized_observed_counts = 0;
    saved.psd = { status: 'unavailable', reason: 'No complete nonzero-count PSD segments were available.', data: null };
    saved.native_outputs.power_spectrum = null; saved.display.original_psd_bins = 0; saved.display.psd_frequency_indices = [];
    restoreOne('generation', saved); render(<Application />);
    expect(await screen.findByRole('img', { name: 'Simulated light curve' })).toBeInTheDocument();
    expect(screen.queryByRole('img', { name: 'Generated power spectrum' })).not.toBeInTheDocument();
    expect(screen.getByText(/No complete nonzero-count PSD segments/)).toHaveTextContent('No replacement spectrum is inferred');
    expect(submitted.generation).toHaveLength(0);
  });

  it('distinguishes held-out false positives, threshold exceedances and localized recovery', async () => {
    restoreOne('recovery', recoveryView()); render(<Application />); await tab('recovery');
    expect(await screen.findByRole('table', { name: 'Recovery calibration threshold' })).toHaveTextContent('62');
    const outcomes = screen.getByRole('table', { name: 'Recovery outcome summaries' });
    expect(outcomes).toHaveTextContent('Held-out null false positives'); expect(outcomes).toHaveTextContent('24 / 32');
    expect(screen.getByRole('table', { name: 'Localized recovery summaries' })).toHaveTextContent('16 / 32');
    expect(screen.getByRole('img', { name: 'Recovery likelihood statistics' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Recovery fractions' })).toBeInTheDocument();
    expect(screen.getByText(/source example is not reused/)).toBeInTheDocument();
    expect(screen.getByText(/8 of 160 trials/)).toBeInTheDocument(); expect(submitted.recovery).toHaveLength(0);
  });

  it('withholds point summaries when calibration fails while retaining requested denominators and reasons', async () => {
    const saved = recoveryView(); saved.status = 'incomplete';
    saved.threshold.status = 'unavailable'; saved.threshold.value = null; saved.threshold.failed_trials = 1; saved.threshold.successful_trials = 63;
    saved.threshold.reason = 'A required calibration fit did not converge.'; saved.threshold.exchangeability_bound = null;
    for (const metric of [saved.metrics.heldout_null, ...saved.metrics.injected.flatMap((row) => [row, row.localized_recovery])]) {
      metric.status = 'incomplete'; metric.estimate = null; metric.valid_trials = 0; metric.unknown_trials = 32; metric.interval = [0, 1];
    }
    saved.failures = [{ index: 12, stage: 'calibration_fit', message: 'The declared optimizer did not converge.' }];
    saved.display.original_failed_trials = 1;
    restoreOne('recovery', saved); render(<Application />); await tab('recovery');
    expect(await screen.findByText('Qualified recovery experiment')).toBeInTheDocument();
    expect(screen.getByText(/calibration threshold is unavailable/)).toHaveTextContent('Recovery decisions are unknown');
    expect(screen.getByRole('table', { name: 'Recovery outcome summaries' })).toHaveTextContent('Withheld: unknown outcomes');
    await userEvent.click(screen.getByRole('button', { name: 'Recorded failed-trial preview (1 displayed)' }));
    expect(await screen.findByRole('table', { name: 'Recovery failed trials' })).toHaveTextContent('The declared optimizer did not converge.');
    expect(submitted.recovery).toHaveLength(0);
  });
});
