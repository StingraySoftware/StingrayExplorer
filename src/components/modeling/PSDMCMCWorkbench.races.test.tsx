import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiResponse } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import type { PosteriorFitSource, PSDPosteriorView, PSDSamplingRequest } from '@/api/posteriorApi';
import { PSD_POSTERIOR_ANALYSIS_LABEL } from '@/api/posteriorSession';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import PSDMCMCWorkbench from './PSDMCMCWorkbench';
import {
  deferred, firstPosteriorId, jsonResponse, posteriorResult, response, secondFitId,
  secondPosteriorId, sourceA, sourceB,
} from './posteriorTestFixtures';

vi.mock('@/components/plots/PlotlyChart', () => ({
  default: ({ data }: { data: unknown }) => <output aria-label="Rendered posterior plot">{JSON.stringify(data)}</output>,
}));

const clients: QueryClient[] = [];
let catalog: PosteriorFitSource[];
let submitted: PSDSamplingRequest[];
let resultQueue: Array<Promise<ApiResponse<PSDPosteriorView>>>;
let resultRequests: number;
let nextStatus: 'completed' | 'running';
let statuses: Map<string, 'completed' | 'running' | 'cancelled'>;
let cancellations: string[];

function Application() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return <QueryClientProvider client={client}>
    <BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}>
      <MemoryRouter initialEntries={['/posterior']}><Routes>
        <Route path="/posterior" element={<><Link to="/other">Leave sampling</Link><PSDMCMCWorkbench /></>} />
        <Route path="/other" element={<Link to="/posterior">Return to sampling</Link>} />
      </Routes></MemoryRouter>
    </BackendContext.Provider>
  </QueryClientProvider>;
}

async function chooseFit(name: string) {
  await userEvent.click(await screen.findByRole('combobox', { name: 'Stored fit' }));
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(name) }));
}

async function beginSampling() {
  await chooseFit(sourceA.name);
  await userEvent.click(screen.getByRole('button', { name: 'Use fit bounds as uniform priors' }));
  fireEvent.change(screen.getByLabelText('Store posterior as'), { target: { value: 'recorded-posterior' } });
  await waitFor(() => expect(screen.getByRole('button', { name: /^Sample posterior$/ })).toBeEnabled());
  await userEvent.click(screen.getByRole('button', { name: /^Sample posterior$/ }));
  await waitFor(() => expect(submitted).toHaveLength(1));
}

async function settle(pending: ReturnType<typeof deferred<ApiResponse<PSDPosteriorView>>>, payload = response(posteriorResult())) {
  await act(async () => { pending.resolve(payload); await pending.promise; });
  await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
}

function storedResult() {
  return savedAnalyses()[PSD_POSTERIOR_ANALYSIS_LABEL];
}

describe('PSD MCMC immutable parents, diagnostics and saved continuity', () => {
  beforeEach(() => {
    publishBackendEpoch(1, true);
    catalog = [sourceA, sourceB]; submitted = []; resultQueue = []; resultRequests = 0;
    nextStatus = 'completed'; statuses = new Map(); cancellations = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === '/api/modeling/posterior/fits') return jsonResponse(response(catalog));
      if (path === '/api/modeling/sample') {
        submitted.push(JSON.parse(String(options?.body)) as PSDSamplingRequest);
        const id = `posterior-job-${submitted.length}`;
        statuses.set(id, nextStatus);
        return jsonResponse(response({ job_id: id }));
      }
      if (/^\/api\/jobs\/posterior-job-\d+$/.test(path)) {
        const id = path.split('/').at(-1)!;
        return jsonResponse(response({ id, type: 'analysis', status: statuses.get(id), progress: 0.5,
          progress_message: 'Sampling retained steps', total_items: 1, completed_items: 0,
          created_at: '2026-11-12T18:00:00.000Z', started_at: null, completed_at: null,
          result: null, error: null, display_name: 'PSD posterior', partial_count: 0 }));
      }
      if (/^\/api\/jobs\/posterior-job-\d+\/cancel$/.test(path)) {
        const id = path.split('/').at(-2)!;
        statuses.set(id, 'cancelled'); cancellations.push(id);
        return jsonResponse(response({ id, status: 'cancelled' }));
      }
      if (/^\/api\/jobs\/posterior-job-\d+\/result$/.test(path)) {
        const pending = resultQueue[resultRequests++];
        if (!pending) throw new Error('No controlled posterior result queued');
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

  it.each(['replacement', 'aba'] as const)('does not attach an old completion after a fit %s selection', async (transition) => {
    const pending = deferred<ApiResponse<PSDPosteriorView>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginSampling();
    await chooseFit(sourceB.name);
    if (transition === 'aba') await chooseFit(sourceA.name);
    await settle(pending);
    expect(storedResult()).toBeUndefined();
    expect(screen.queryByText(`Result ID: ${firstPosteriorId}`, { exact: true })).not.toBeInTheDocument();
  });

  it.each(['fit ID', 'fit session', 'source ID', 'source session'] as const)('rejects a completed posterior with a mismatched %s', async (field) => {
    const pending = deferred<ApiResponse<PSDPosteriorView>>();
    resultQueue.push(pending.promise);
    render(<Application />);
    await beginSampling();
    const wrong = posteriorResult();
    if (field === 'fit ID') wrong.parent_fit.result_id = secondFitId;
    if (field === 'fit session') wrong.parent_fit.backend_session_id = 'different-fit-session';
    if (field === 'source ID') wrong.source_spectrum.result_id = sourceB.parent.result_id;
    if (field === 'source session') wrong.source_spectrum.backend_session_id = 'different-spectrum-session';
    await settle(pending, response(wrong));
    expect(storedResult()).toBeUndefined();
    expect(screen.queryByText(`Result ID: ${firstPosteriorId}`, { exact: true })).not.toBeInTheDocument();
  });

  it.each(['fit ID', 'fit session', 'source ID', 'source session'] as const)('rejects the old response after a same-name %s replacement is discovered by refresh', async (field) => {
    const pending = deferred<ApiResponse<PSDPosteriorView>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginSampling();
    const replacement = { ...sourceA, parent: { ...sourceA.parent } };
    if (field === 'fit ID') replacement.result_id = secondFitId;
    if (field === 'fit session') replacement.backend_session_id = 'replacement-fit-session';
    if (field === 'source ID') replacement.parent.result_id = sourceB.parent.result_id;
    if (field === 'source session') replacement.parent.backend_session_id = 'replacement-spectrum-session';
    catalog = [replacement, sourceB];
    await userEvent.click(screen.getByRole('button', { name: 'Refresh fits' }));
    await screen.findByText(/Saved fit unavailable in the current backend/);
    await settle(pending);
    expect(storedResult()).toBeUndefined();
  });

  it('rejects an obsolete backend response before React rerenders after restart', async () => {
    const pending = deferred<ApiResponse<PSDPosteriorView>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginSampling();
    act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); });
    await settle(pending);
    expect(storedResult()).toBeUndefined();
  });

  it('does not submit from an old valid render during a same-generation backend transition', async () => {
    render(<Application />);
    await chooseFit(sourceA.name);
    await userEvent.click(screen.getByRole('button', { name: 'Use fit bounds as uniform priors' }));
    const sample = screen.getByRole('button', { name: /^Sample posterior$/ });
    await waitFor(() => expect(sample).toBeEnabled());
    // This event uses the existing DOM and its rendered callback before React
    // can commit the replacement lifetime. A fresh capture inside that old
    // callback must not give its old form authority over the new backend.
    act(() => {
      publishBackendEpoch(1, false);
      publishBackendEpoch(1, true);
      fireEvent.click(sample);
    });
    // ApiClient awaits the native-port lookup before reaching fetch, so allow
    // queued request microtasks to run before checking the submission boundary.
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
    expect(storedResult()).toBeUndefined();
    expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('completes while its route is away and restores the submitted draft after catalog eviction', async () => {
    const pending = deferred<ApiResponse<PSDPosteriorView>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginSampling();
    await userEvent.click(screen.getByRole('link', { name: 'Leave sampling' }));
    expect(getWorkspaceChanges().pending).toBe(true);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 5)); });
    await settle(pending);
    expect(storedResult().resultIdentity?.resultId).toBe(firstPosteriorId);
    await userEvent.click(screen.getByRole('link', { name: 'Return to sampling' }));
    expect(await screen.findByText(`Result ID: ${firstPosteriorId}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByLabelText('Store posterior as')).toHaveValue('recorded-posterior');
    expect(submitted).toHaveLength(1);
  });

  it('keeps the previous posterior and submitted inputs after a later sampling failure', async () => {
    resultQueue.push(Promise.resolve(response(posteriorResult())));
    render(<Application />);
    await beginSampling();
    await screen.findByText(`Result ID: ${firstPosteriorId}`, { exact: true });
    const oldInputs = structuredClone(storedResult().resultInputs);
    resultQueue.push(Promise.resolve({ success: false, data: null, message: 'The sampler could not initialize.', error: null, warnings: ['Review the selected prior support.'] }));
    fireEvent.change(screen.getByLabelText('Store posterior as'), { target: { value: 'next-posterior' } });
    await userEvent.click(screen.getByRole('button', { name: /^Sample posterior$/ }));
    await screen.findByText('The sampler could not initialize.');
    expect(screen.getByText(`Result ID: ${firstPosteriorId}`, { exact: true })).toBeInTheDocument();
    expect(storedResult().resultInputs).toEqual(oldInputs);
    expect(screen.getByText('Recorded posterior advisory.')).toBeInTheDocument();
    expect(screen.getByText('Review the selected prior support.')).toBeInTheDocument();
    expect(screen.getByLabelText('Store posterior as')).toHaveValue('next-posterior');
  });

  it('cancels the tracked scientific job while preserving the prior posterior', async () => {
    resultQueue.push(Promise.resolve(response(posteriorResult())));
    render(<Application />);
    await beginSampling();
    await screen.findByText(`Result ID: ${firstPosteriorId}`, { exact: true });
    nextStatus = 'running';
    fireEvent.change(screen.getByLabelText('Store posterior as'), { target: { value: 'cancelled-posterior' } });
    await userEvent.click(screen.getByRole('button', { name: /^Sample posterior$/ }));
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel sampling' }));
    await screen.findByText('The background analysis was cancelled');
    expect(cancellations).toEqual(['posterior-job-2']);
    expect(screen.getByText(`Result ID: ${firstPosteriorId}`, { exact: true })).toBeInTheDocument();
    expect(storedResult().resultIdentity?.resultId).toBe(firstPosteriorId);
    expect(resultRequests).toBe(1);
  });

  it('opens saved samples read-only without sampling and fences an older pending completion', async () => {
    const pending = deferred<ApiResponse<PSDPosteriorView>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginSampling();
    const saved = posteriorResult(secondPosteriorId);
    act(() => restoreAnalyses({ [PSD_POSTERIOR_ANALYSIS_LABEL]: {
      result: saved, resultInputs: saved.settings.requested,
      resultIdentity: { resultId: saved.result_id, backendSessionId: saved.backend_session_id, backendGeneration: 1, completedAt: saved.created_at },
      warnings: ['Saved response advisory.'], stale: true,
    } }));
    await settle(pending);
    expect(await screen.findByText(`Result ID: ${secondPosteriorId}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByText(/Read-only posterior snapshot\./)).toBeInTheDocument();
    expect(screen.getByText('Saved response advisory.')).toBeInTheDocument();
    expect(storedResult().resultIdentity?.resultId).toBe(secondPosteriorId);
    expect(submitted).toHaveLength(1);
  });

  it('restores a qualified posterior without interpreting provisional quantiles as adequate sampling', async () => {
    const saved = posteriorResult(firstPosteriorId, sourceA, false);
    restoreWorkspaceSession({ version: 1, fields: {} });
    restoreAnalyses({ [PSD_POSTERIOR_ANALYSIS_LABEL]: {
      result: saved, resultInputs: saved.settings.requested,
      resultIdentity: { resultId: saved.result_id, backendSessionId: saved.backend_session_id, backendGeneration: 1, completedAt: saved.created_at },
      warnings: [], stale: true,
    } });
    render(<Application />);
    expect(await screen.findByRole('region', { name: 'PSD posterior result' })).toBeInTheDocument();
    expect(screen.getByText('Qualified sampling result')).toBeInTheDocument();
    expect(screen.getByText('Provisional sample quantiles')).toBeInTheDocument();
    expect(screen.queryByText('Conditional posterior quantiles')).not.toBeInTheDocument();
    expect(screen.getByText('This retained chain is too short to assess autocorrelation reliably.')).toBeInTheDocument();
    expect(screen.getByText(/R-hat is not computed from ensemble walkers/)).toBeInTheDocument();
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
  });

  it('distinguishes mean-model uncertainty, predictive measurement scatter, and bounded display previews', async () => {
    resultQueue.push(Promise.resolve(response(posteriorResult())));
    render(<Application />);
    await beginSampling();
    await screen.findByRole('region', { name: 'PSD posterior result' });
    expect(screen.getByText('Adequate sampling diagnostics')).toBeInTheDocument();
    expect(screen.getByText('Conditional posterior quantiles')).toBeInTheDocument();
    expect(screen.getByText(/observed-power predictive bands also include Gamma measurement scatter/)).toBeInTheDocument();
    expect(screen.getByText(/4 of 8,000 draws/)).toHaveTextContent('Recorded summaries were computed from the complete retained chain.');
    expect(screen.getByText(/Full-chain export and project preservation require the matching stored posterior product/)).toHaveTextContent('This display view contains recorded summaries and previews.');
    const plots = screen.getAllByLabelText('Rendered posterior plot');
    const predictive = JSON.parse(plots[0].textContent!) as Array<{ name: string; y: number[] }>;
    expect(predictive.find((trace) => trace.name === 'Mean-model uncertainty interval')?.y).toEqual([2.4, 2.4, 2.4, 2.4]);
    expect(predictive.find((trace) => trace.name === 'Observed-power predictive interval')?.y).toEqual([4, 4, 4, 4]);
    expect(screen.getByRole('img', { name: 'Posterior traces' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Posterior marginals' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Posterior correlation' })).toBeInTheDocument();
    expect(screen.getByRole('table', { name: 'Sampling diagnostics' })).toHaveTextContent('1600.00');
    expect(screen.queryByText(/Sampling converged/)).not.toBeInTheDocument();
  });

  it('does not claim full-chain export availability for a historical display snapshot alone', async () => {
    const saved = posteriorResult();
    saved.display.export_full_chain_available = false;
    saved.display.full_chain_diagnostics_verified = false;
    restoreAnalyses({ [PSD_POSTERIOR_ANALYSIS_LABEL]: {
      result: saved, resultInputs: saved.settings.requested,
      resultIdentity: { resultId: saved.result_id, backendSessionId: saved.backend_session_id, backendGeneration: 1, completedAt: saved.created_at },
      warnings: [], stale: true,
    } });
    render(<Application />);
    expect(await screen.findByText(/Only a display snapshot is available/)).toBeInTheDocument();
    expect(screen.getByText(/It does not contain the full posterior chain\./)).toBeInTheDocument();
    expect(screen.queryByText(/This display view contains recorded summaries and previews\./)).not.toBeInTheDocument();
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
  });

  it('keeps unverified historical diagnostics provisional even if their saved metadata claims adequacy', async () => {
    const saved = posteriorResult();
    saved.display.full_chain_diagnostics_verified = false;
    expect(saved.diagnostics.status).toBe('adequate');
    expect(saved.diagnostics.reliable).toBe(true);
    restoreAnalyses({ [PSD_POSTERIOR_ANALYSIS_LABEL]: {
      result: saved, resultInputs: saved.settings.requested,
      resultIdentity: { resultId: saved.result_id, backendSessionId: saved.backend_session_id, backendGeneration: 1, completedAt: saved.created_at },
      warnings: [], stale: true,
    } });
    render(<Application />);
    expect(await screen.findByText(/Historical preview: full-chain diagnostics are unavailable or unverified/)).toBeInTheDocument();
    expect(screen.getByText('Qualified sampling result')).toBeInTheDocument();
    expect(screen.getByText('Provisional sample quantiles')).toBeInTheDocument();
    expect(screen.queryByText('Adequate sampling diagnostics')).not.toBeInTheDocument();
    expect(screen.queryByText('Conditional posterior quantiles')).not.toBeInTheDocument();
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
  });
});
