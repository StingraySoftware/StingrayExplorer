import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiResponse } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import type { PSDFitRequest, PSDFitResult, PSDSource } from '@/api/modelingApi';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import type { BackendState } from '@/hooks/useBackendStatus';
import PSDModelingWorkbench from './PSDModelingWorkbench';

vi.mock('@/components/plots/PlotlyChart', () => ({
  default: ({ data }: { data: unknown }) => <output aria-label="Rendered fit curves">{JSON.stringify(data)}</output>,
}));

const ANALYSIS_LABEL = 'PSD Fitting';
const firstParentId = '11111111-1111-4111-8111-111111111111';
const secondParentId = '22222222-2222-4222-8222-222222222222';
const firstFitId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const secondFitId = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const ready: BackendState = { generation: 1, phase: 'ready', port: 50001, isReady: true, error: null };
const sourceA: PSDSource = {
  name: 'source-a', result_id: firstParentId, backend_session_id: 'scientific-parent-session',
  kind: 'averaged_power_spectrum', norm: 'leahy', n_bins: 4, frequency_range: [1, 4],
  averages: 8, eligible: true, reason: null, warnings: [],
};
const sourceB: PSDSource = { ...sourceA, name: 'source-b', result_id: secondParentId };

function fitResult(id = firstFitId, parent = sourceA): PSDFitResult {
  return {
    schema: 'stingray-explorer.psd-fit.v1', name: 'saved-fit', result_id: id,
    backend_session_id: 'scientific-fit-session', created_at: '2026-11-12T17:00:00.000Z',
    parent: { name: parent.name, result_id: parent.result_id!, backend_session_id: parent.backend_session_id! },
    model: 'constant', norm: 'leahy', reference_frequency: 1, parameter_convention: { noise: 'constant mean power' },
    freq: [1, 2, 3, 4], power: [1, 2, 3, 2], m: 8,
    model_power: [2, 2, 2, 2], ratio: [0.5, 1, 1.5, 1], components: { noise: [2, 2, 2, 2] },
    parameters: [{ name: 'noise', value: 2, initial_value: 1.5, lower: 0.01, upper: 10,
      fixed: false, standard_error: 0.25, at_bound: false }],
    statistics: { log_likelihood: -5, negative_log_likelihood: 5, deviance: 10,
      saturated_deviance: 2, aic: 12, bic: 11.3862943611, n_bins: 4, n_free: 1 },
    convergence: { success: true, status: 0, message: 'Converged', iterations: 4, evaluations: 10,
      selected_start: 0, starts_attempted: 3, starts_converged: 3, gradient_norm: 0 },
    uncertainty: { method: 'observed_hessian', status: 'available', parameter_order: ['noise'],
      covariance: [[0.0625]], correlation: [[1]], condition_number: 1,
      limitations: ['Local Hessian errors describe the fitted likelihood near its optimum.'] },
    settings: {
      requested: { model: 'constant', min_freq: 1, max_freq: 4,
        parameters: { noise: { value: 1.5, lower: 0.01, upper: 10, fixed: false } } },
      effective: { min_freq: 1, max_freq: 4, n_bins: 4, averages: 8 },
    },
    warnings: ['Recorded fit advisory.'],
    provenance: { operation: 'psd_fit', parent_result: { name: parent.name, result_id: parent.result_id } },
  };
}

function response<T>(data: T, warnings: string[] = []): ApiResponse<T> {
  return { success: true, data, message: 'Done', error: null, warnings };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => { resolve = complete; });
  return { promise, resolve };
}

function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } });
}

const clients: QueryClient[] = [];
let catalog: PSDSource[];
let resultRequests: number;
let submitted: PSDFitRequest[];
let resultQueue: Array<Promise<ApiResponse<PSDFitResult>>>;

function Application({ backend = ready }: { backend?: BackendState }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return (
    <QueryClientProvider client={client}>
      <BackendContext.Provider value={backend}>
        <MemoryRouter initialEntries={['/fit']}>
          <Routes>
            <Route path="/fit" element={<><Link to="/other">Leave fitting</Link><PSDModelingWorkbench /></>} />
            <Route path="/other" element={<Link to="/fit">Return to fitting</Link>} />
          </Routes>
        </MemoryRouter>
      </BackendContext.Provider>
    </QueryClientProvider>
  );
}

async function chooseParent(name: string) {
  await userEvent.click(await screen.findByRole('combobox', { name: 'Stored power spectrum' }));
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(name) }));
}

async function beginFit() {
  await chooseParent(sourceA.name);
  fireEvent.change(screen.getByLabelText('Store fit as'), { target: { value: 'saved-fit' } });
  await waitFor(() => expect(screen.getByRole('button', { name: /^Fit PSD$/ })).toBeEnabled());
  await userEvent.click(screen.getByRole('button', { name: /^Fit PSD$/ }));
  await waitFor(() => expect(resultRequests).toBe(1));
}

async function settle(pending: ReturnType<typeof deferred<ApiResponse<PSDFitResult>>>, payload = response(fitResult())) {
  await act(async () => { pending.resolve(payload); await pending.promise; });
  await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
}

describe('PSD fitting parent authority and workspace continuity', () => {
  beforeEach(() => {
    publishBackendEpoch(1, true);
    catalog = [sourceA, sourceB];
    submitted = [];
    resultRequests = 0;
    resultQueue = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === '/api/modeling/spectra') return jsonResponse(response(catalog));
      if (path === '/api/modeling/fit') {
        submitted.push(JSON.parse(String(options?.body)) as PSDFitRequest);
        return jsonResponse(response({ job_id: `fit-job-${submitted.length}` }));
      }
      if (/^\/api\/jobs\/fit-job-\d+$/.test(path)) return jsonResponse(response({
        id: path.split('/').at(-1), type: 'analysis', status: 'completed', progress: 1,
        progress_message: 'Fit complete', total_items: 1, completed_items: 1,
        created_at: '2026-11-12T17:00:00.000Z', started_at: null, completed_at: null,
        result: null, error: null, display_name: 'PSD fit', partial_count: 0,
      }));
      if (/^\/api\/jobs\/fit-job-\d+\/result$/.test(path)) {
        const pending = resultQueue[resultRequests++];
        if (!pending) throw new Error('No controlled final result queued');
        return jsonResponse(await pending);
      }
      throw new Error(`Unexpected request: ${path}`);
    }));
  });

  afterEach(() => {
    cleanup();
    for (const client of clients.splice(0)) client.clear();
    vi.unstubAllGlobals();
    restoreAnalyses({});
    publishBackendEpoch(null, true);
  });

  it.each(['replacement', 'aba'] as const)('does not persist a pending fit after a parent %s', async (transition) => {
    const pending = deferred<ApiResponse<PSDFitResult>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginFit();
    expect(getWorkspaceChanges().pending).toBe(true);
    await chooseParent(sourceB.name);
    if (transition === 'aba') await chooseParent(sourceA.name);
    await settle(pending);
    expect(savedAnalyses()[ANALYSIS_LABEL]).toBeUndefined();
    expect(screen.queryByText(`Result ID: ${firstFitId}`, { exact: true })).not.toBeInTheDocument();
  });

  it('rejects a success carrying a different parent identity', async () => {
    const pending = deferred<ApiResponse<PSDFitResult>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginFit();
    await settle(pending, response(fitResult(firstFitId, sourceB)));
    expect(savedAnalyses()[ANALYSIS_LABEL]).toBeUndefined();
  });

  it('rejects a pending fit when a catalog refresh replaces the same stored name with a new identity', async () => {
    const pending = deferred<ApiResponse<PSDFitResult>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginFit();
    // A name is only a lookup key. The replacement spectrum has a different
    // immutable identity even though its displayed name has not changed.
    catalog = [{ ...sourceA, result_id: secondParentId }, sourceB];
    await userEvent.click(screen.getByRole('button', { name: 'Refresh spectra' }));
    await screen.findByText('Saved source unavailable in the current backend');
    await settle(pending);
    expect(savedAnalyses()[ANALYSIS_LABEL]).toBeUndefined();
    expect(screen.queryByText(`Result ID: ${firstFitId}`, { exact: true })).not.toBeInTheDocument();
  });

  it('accepts a valid pending fit while its route is away and retains its submitted draft', async () => {
    const pending = deferred<ApiResponse<PSDFitResult>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginFit();
    await userEvent.click(screen.getByRole('link', { name: 'Leave fitting' }));
    expect(getWorkspaceChanges().pending).toBe(true);
    await settle(pending);
    expect(savedAnalyses()[ANALYSIS_LABEL].resultIdentity?.resultId).toBe(firstFitId);
    await userEvent.click(screen.getByRole('link', { name: 'Return to fitting' }));
    expect(await screen.findByText(`Result ID: ${firstFitId}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByLabelText('Store fit as')).toHaveValue('saved-fit');
    expect(submitted).toHaveLength(1);
    expect(screen.getByText('Recorded fit advisory.')).toBeInTheDocument();
  });

  it('rejects the old fit after an unavailable/ready transition before React rerenders', async () => {
    const pending = deferred<ApiResponse<PSDFitResult>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginFit();
    act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); });
    await settle(pending);
    expect(savedAnalyses()[ANALYSIS_LABEL]).toBeUndefined();
  });

  it('retains pending authority when returning to a route whose catalog cache was evicted', async () => {
    const pending = deferred<ApiResponse<PSDFitResult>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginFit();
    await userEvent.click(screen.getByRole('link', { name: 'Leave fitting' }));
    // gcTime=0 deliberately removes the catalog while the page has no
    // observers. Loading the unchanged source again is not an A -> B change.
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 5)); });
    await userEvent.click(screen.getByRole('link', { name: 'Return to fitting' }));
    await screen.findByRole('combobox', { name: 'Stored power spectrum' });
    expect(getWorkspaceChanges().pending).toBe(true);
    await settle(pending);
    expect(savedAnalyses()[ANALYSIS_LABEL].resultIdentity?.resultId).toBe(firstFitId);
    expect(await screen.findByText(`Result ID: ${firstFitId}`, { exact: true })).toBeInTheDocument();
    expect(submitted).toHaveLength(1);
  });

  it('shows a restored fit read-only without rerunning and keeps it against an older completion', async () => {
    const pending = deferred<ApiResponse<PSDFitResult>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginFit();
    const saved = fitResult(secondFitId);
    act(() => restoreAnalyses({ [ANALYSIS_LABEL]: {
      result: saved, resultInputs: { ...saved.settings.requested, name: sourceA.name, expected_result_id: firstParentId },
      resultIdentity: { resultId: secondFitId, backendSessionId: saved.backend_session_id,
        backendGeneration: 1, completedAt: saved.created_at },
      warnings: ['Saved response advisory.'], stale: false,
    } }));
    await settle(pending);
    expect(await screen.findByText(`Result ID: ${secondFitId}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByText(/previous backend session and is read-only/)).toBeInTheDocument();
    expect(screen.getByText('Recorded fit advisory.')).toBeInTheDocument();
    expect(screen.getByText('Saved response advisory.')).toBeInTheDocument();
    expect(savedAnalyses()[ANALYSIS_LABEL].resultIdentity?.resultId).toBe(secondFitId);
    expect(submitted).toHaveLength(1);
  });

  it('keeps a prior successful fit and its frozen settings after a later failure', async () => {
    resultQueue.push(Promise.resolve(response(fitResult())));
    render(<Application />);
    await beginFit();
    await screen.findByText(`Result ID: ${firstFitId}`, { exact: true });
    const initialInputs = structuredClone(savedAnalyses()[ANALYSIS_LABEL].resultInputs);
    fireEvent.change(screen.getByLabelText('Store fit as'), { target: { value: 'later-fit' } });
    resultQueue.push(Promise.resolve({ success: false, data: null, message: 'The candidate did not converge.', error: null,
      warnings: ['Try another starting point.'] }));
    await userEvent.click(screen.getByRole('button', { name: /^Fit PSD$/ }));
    await screen.findByText('The candidate did not converge.');
    expect(screen.getByText(`Result ID: ${firstFitId}`, { exact: true })).toBeInTheDocument();
    expect(savedAnalyses()[ANALYSIS_LABEL].resultInputs).toEqual(initialInputs);
    expect(screen.getByText('Recorded fit advisory.')).toBeInTheDocument();
    expect(screen.getByText('Try another starting point.')).toBeInTheDocument();
    expect(screen.getByLabelText('Store fit as')).toHaveValue('later-fit');
  });

  it('keeps a previous fit when a successful envelope contains a nonconverged candidate', async () => {
    resultQueue.push(Promise.resolve(response(fitResult())));
    render(<Application />);
    await beginFit();
    await screen.findByText(`Result ID: ${firstFitId}`, { exact: true });
    const initialInputs = structuredClone(savedAnalyses()[ANALYSIS_LABEL].resultInputs);
    const failedCandidate = fitResult(secondFitId);
    failedCandidate.convergence = {
      ...failedCandidate.convergence, success: false, status: 1, message: 'Iteration limit reached',
    };
    failedCandidate.warnings = ['The Hessian estimate is unreliable for this candidate.'];
    resultQueue.push(Promise.resolve(response(failedCandidate, failedCandidate.warnings)));
    fireEvent.change(screen.getByLabelText('Noise level starting value'), { target: { value: '3' } });
    await userEvent.click(screen.getByRole('button', { name: /^Fit PSD$/ }));
    await screen.findByText('The optimizer did not converge: Iteration limit reached');
    expect(screen.getByText(`Result ID: ${firstFitId}`, { exact: true })).toBeInTheDocument();
    expect(screen.queryByText(`Result ID: ${secondFitId}`, { exact: true })).not.toBeInTheDocument();
    expect(savedAnalyses()[ANALYSIS_LABEL].resultInputs).toEqual(initialInputs);
    expect(screen.getByLabelText('Noise level starting value')).toHaveValue('3');
    expect(screen.getByText('Recorded fit advisory.')).toBeInTheDocument();
    expect(screen.getByText('The Hessian estimate is unreliable for this candidate.')).toBeInTheDocument();
  });

  it('opens a saved snapshot without issuing any fit request', async () => {
    const saved = fitResult();
    restoreWorkspaceSession({ version: 1, fields: {} });
    restoreAnalyses({ [ANALYSIS_LABEL]: {
      result: saved, resultInputs: saved.settings.requested, resultIdentity: {
        resultId: firstFitId, backendGeneration: 1, backendSessionId: saved.backend_session_id,
        completedAt: saved.created_at,
      }, warnings: [], stale: true,
    } });
    render(<Application />);
    expect(await screen.findByText(`Result ID: ${firstFitId}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByText(/previous backend session and is read-only/)).toBeInTheDocument();
    expect(screen.getAllByLabelText('Rendered fit curves').length).toBeGreaterThan(0);
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
  });
});
