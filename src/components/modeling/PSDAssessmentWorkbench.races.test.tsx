import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiResponse } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { PSD_ASSESSMENT_ANALYSIS_LABEL } from '@/api/assessmentSession';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { PSD_ASSESSMENT_DRAFT_KEY } from '@/api/assessmentDraft';
import { BackendContext } from '@/context/BackendContext';
import PSDAssessmentWorkbench from './PSDAssessmentWorkbench';
import {
  alternativeFitA, alternativeFitB, alternativePeerA, assessmentCatalog, assessmentResult,
  deferred, firstAssessmentId, jsonResponse, nullFitA, nullFitB, nullPosteriorA,
  nullPosteriorB, posteriorPeerA, response, secondAssessmentId,
} from './assessmentTestFixtures';

vi.mock('@/components/plots/PlotlyChart', () => ({
  default: ({ data, layout }: { data: unknown; layout?: unknown }) => <output aria-label="Rendered assessment plot">{JSON.stringify({ data, layout })}</output>,
}));

type TestResult = ReturnType<typeof assessmentResult>;
const clients: QueryClient[] = [];
let catalog: ReturnType<typeof assessmentCatalog>;
let submitted: Array<Record<string, unknown>>;
let resultQueue: Array<Promise<ApiResponse<TestResult>>>;
let resultRequests: number;
let nextStatus: 'completed' | 'running';
let statuses: Map<string, 'completed' | 'running' | 'cancelled'>;
let cancellations: string[];
let unexpectedRequests: string[];

function Application() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return <QueryClientProvider client={client}>
    <BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}>
      <MemoryRouter initialEntries={['/assessment']}><Routes>
        <Route path="/assessment" element={<><Link to="/other">Leave assessment</Link><PSDAssessmentWorkbench /></>} />
        <Route path="/other" element={<Link to="/assessment">Return to assessment</Link>} />
      </Routes></MemoryRouter>
    </BackendContext.Provider>
  </QueryClientProvider>;
}

async function choose(label: string, name: string) {
  await userEvent.click(await screen.findByRole('combobox', { name: label }));
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name}(?:\\s|$)`) }));
}

async function selectInputs() {
  await choose('Null continuum fit', nullFitA.name);
  await choose('Continuum plus Lorentzian fit', alternativeFitA.name);
  await choose('Null posterior', nullPosteriorA.name);
  fireEvent.change(screen.getByLabelText('Store assessment as'), { target: { value: 'recorded-assessment' } });
  fireEvent.change(screen.getByLabelText('Simulations'), { target: { value: '64' } });
  fireEvent.change(screen.getByLabelText('Random seed'), { target: { value: '42' } });
  await waitFor(() => expect(screen.getByRole('button', { name: /^Assess QPO candidate$/ })).toBeEnabled());
}

async function beginAssessment() {
  await selectInputs();
  await userEvent.click(screen.getByRole('button', { name: /^Assess QPO candidate$/ }));
  await waitFor(() => expect(submitted).toHaveLength(1));
}

async function settle(pending: ReturnType<typeof deferred<ApiResponse<TestResult>>>, payload = response(assessmentResult())) {
  await act(async () => { pending.resolve(payload); await pending.promise; });
  await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false));
}

function storedResult() {
  return savedAnalyses()[PSD_ASSESSMENT_ANALYSIS_LABEL];
}

function restoreResult(saved = assessmentResult()) {
  restoreAnalyses({ [PSD_ASSESSMENT_ANALYSIS_LABEL]: {
    result: saved, resultInputs: saved.settings.requested,
    resultIdentity: { resultId: saved.result_id, backendSessionId: saved.backend_session_id, backendGeneration: 1, completedAt: saved.created_at },
    warnings: ['Saved assessment response advisory.'], stale: true,
  } });
}

describe('PSD assessment parent authority, saved continuity and qualified tails', () => {
  beforeEach(() => {
    publishBackendEpoch(1, true);
    catalog = assessmentCatalog(); submitted = []; resultQueue = []; resultRequests = 0;
    nextStatus = 'completed'; statuses = new Map(); cancellations = []; unexpectedRequests = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === '/api/modeling/assessment/inputs') return jsonResponse(response(catalog));
      if (path === '/api/modeling/assess') {
        submitted.push(JSON.parse(String(options?.body)) as Record<string, unknown>);
        const id = `assessment-job-${submitted.length}`;
        statuses.set(id, nextStatus);
        return jsonResponse(response({ job_id: id }));
      }
      if (/^\/api\/jobs\/assessment-job-\d+$/.test(path)) {
        const id = path.split('/').at(-1)!;
        return jsonResponse(response({ id, type: 'analysis', status: statuses.get(id), progress: 0.5,
          progress_message: 'Simulating the declared candidate search', total_items: 1, completed_items: 0,
          created_at: '2026-11-15T12:20:00.000Z', started_at: null, completed_at: null,
          result: null, error: null, display_name: 'PSD assessment', partial_count: 0 }));
      }
      if (/^\/api\/jobs\/assessment-job-\d+\/cancel$/.test(path)) {
        const id = path.split('/').at(-2)!;
        statuses.set(id, 'cancelled'); cancellations.push(id);
        return jsonResponse(response({ id, status: 'cancelled' }));
      }
      if (/^\/api\/jobs\/assessment-job-\d+\/result$/.test(path)) {
        const pending = resultQueue[resultRequests++];
        if (!pending) throw new Error('No controlled assessment result queued');
        return jsonResponse(await pending);
      }
      unexpectedRequests.push(path);
      throw new Error(`Unexpected request: ${path}`);
    }));
  });

  afterEach(() => {
    expect(unexpectedRequests).toEqual([]);
    cleanup();
    for (const client of clients.splice(0)) client.clear();
    vi.unstubAllGlobals();
    restoreAnalyses({});
    publishBackendEpoch(null, true);
  });

  it.each(['null fit', 'alternative fit', 'posterior'] as const)('fences an old completion after an ABA change of the %s', async (parent) => {
    const pending = deferred<ApiResponse<TestResult>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginAssessment();
    if (parent === 'null fit') {
      await choose('Null continuum fit', nullFitB.name);
      await choose('Null continuum fit', nullFitA.name);
      await choose('Null posterior', nullPosteriorA.name);
    } else if (parent === 'alternative fit') {
      await choose('Continuum plus Lorentzian fit', alternativePeerA.name);
      await choose('Continuum plus Lorentzian fit', alternativeFitA.name);
    } else {
      await choose('Null posterior', posteriorPeerA.name);
      await choose('Null posterior', nullPosteriorA.name);
    }
    await settle(pending);
    expect(storedResult()).toBeUndefined();
    expect(screen.queryByText(`Result ID: ${firstAssessmentId}`, { exact: true })).not.toBeInTheDocument();
  });

  it.each(['null fit', 'alternative fit', 'posterior', 'source spectrum'] as const)('rejects a response with a different %s immutable ID', async (parent) => {
    const pending = deferred<ApiResponse<TestResult>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginAssessment();
    const wrong = assessmentResult();
    const field = { 'null fit': 'null_fit', 'alternative fit': 'alternative_fit', posterior: 'null_posterior', 'source spectrum': 'source_spectrum' } as const;
    wrong[field[parent]].result_id = 'unrelated-result-id';
    await settle(pending, response(wrong));
    expect(storedResult()).toBeUndefined();
  });

  it.each(['null fit', 'alternative fit', 'posterior', 'source spectrum'] as const)('rejects a response with a different %s session', async (parent) => {
    const pending = deferred<ApiResponse<TestResult>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginAssessment();
    const wrong = assessmentResult();
    const field = { 'null fit': 'null_fit', 'alternative fit': 'alternative_fit', posterior: 'null_posterior', 'source spectrum': 'source_spectrum' } as const;
    wrong[field[parent]].backend_session_id = 'unrelated-session';
    await settle(pending, response(wrong));
    expect(storedResult()).toBeUndefined();
  });

  it.each(['null fit', 'alternative fit', 'posterior'] as const)('invalidates pending authority when refresh discovers a same-name %s replacement', async (parent) => {
    const pending = deferred<ApiResponse<TestResult>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginAssessment();
    if (parent === 'posterior') catalog.posteriors = catalog.posteriors.map((item) => item.name === nullPosteriorA.name ? { ...item, result_id: nullPosteriorB.result_id } : item);
    else {
      const replaced = parent === 'null fit' ? nullFitA : alternativeFitA;
      const otherId = parent === 'null fit' ? nullFitB.result_id : alternativeFitB.result_id;
      catalog.fits = catalog.fits.map((item) => item.name === replaced.name ? { ...item, result_id: otherId } : item);
    }
    await userEvent.click(screen.getByRole('button', { name: 'Refresh inputs' }));
    await screen.findByText(/Saved .* unavailable in the current backend/);
    await settle(pending);
    expect(storedResult()).toBeUndefined();
  });

  it('rejects an obsolete backend completion before a same-generation restart rerenders the page', async () => {
    const pending = deferred<ApiResponse<TestResult>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginAssessment();
    act(() => { publishBackendEpoch(1, false); publishBackendEpoch(1, true); });
    await settle(pending);
    expect(storedResult()).toBeUndefined();
  });

  it('does not submit from the old valid DOM during a same-generation backend transition', async () => {
    render(<Application />);
    await selectInputs();
    const assess = screen.getByRole('button', { name: /^Assess QPO candidate$/ });
    act(() => {
      publishBackendEpoch(1, false);
      publishBackendEpoch(1, true);
      fireEvent.click(assess);
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
    expect(storedResult()).toBeUndefined();
    expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('does not submit from the old valid DOM immediately after same-epoch project restoration', async () => {
    render(<Application />);
    await selectInputs();
    const oldButton = screen.getByRole('button', { name: /^Assess QPO candidate$/ });
    expect(oldButton).toBeEnabled();
    const restored = assessmentResult(secondAssessmentId);
    act(() => {
      // Keep the raw draft unchanged here so a draft-identity guard cannot
      // substitute for the independent restored-analysis authority fence.
      restoreResult(restored);
      expect(screen.queryByText(`Result ID: ${secondAssessmentId}`, { exact: true })).not.toBeInTheDocument();
      expect(oldButton).toBeEnabled();
      fireEvent.click(oldButton);
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
    expect(storedResult().resultIdentity?.resultId).toBe(secondAssessmentId);
    expect(getWorkspaceChanges().pending).toBe(false);
    const restoredButton = screen.getByRole('button', { name: /^Assess QPO candidate$/ });
    expect(restoredButton).toBeEnabled();
    act(() => {
      restoreWorkspaceSession({ version: 1, fields: {
        [PSD_ASSESSMENT_DRAFT_KEY]: {
          nullFit: '', alternativeFit: '', posterior: '', outputName: 'restored-project-draft',
          simulations: '32', seed: '101', maxIterations: '100', starts: '2',
        },
      } });
      restoreAnalyses({});
      // The old form is still committed here. This click must not acquire the
      // restored workspace's newly incremented source revision as authority.
      expect(restoredButton).toBeEnabled();
      expect(screen.getByLabelText('Store assessment as')).toHaveValue('recorded-assessment');
      expect(screen.getByRole('combobox', { name: 'Null continuum fit' })).toHaveTextContent(nullFitA.name);
      fireEvent.click(restoredButton);
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
    expect(storedResult()).toBeUndefined();
    expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('does not submit from the old valid DOM before an externally changed draft commits', async () => {
    render(<Application />);
    await selectInputs();
    const oldButton = screen.getByRole('button', { name: /^Assess QPO candidate$/ });
    expect(oldButton).toBeEnabled();
    const savedDraft = workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY] as Record<string, unknown>;
    act(() => {
      setWorkspaceFields({ [PSD_ASSESSMENT_DRAFT_KEY]: { ...savedDraft, simulations: '31' } });
      expect((workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY] as Record<string, unknown>).simulations).toBe('31');
      expect(screen.getByLabelText('Simulations')).toHaveValue('64');
      expect(oldButton).toBeEnabled();
      fireEvent.click(oldButton);
    });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
    expect(storedResult()).toBeUndefined();
    expect(getWorkspaceChanges().pending).toBe(false);
  });

  it('finishes while the route is away and restores the result and unsent draft on return', async () => {
    const pending = deferred<ApiResponse<TestResult>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginAssessment();
    fireEvent.change(screen.getByLabelText('Store assessment as'), { target: { value: 'unsent-next-assessment' } });
    fireEvent.change(screen.getByLabelText('Simulations'), { target: { value: '128' } });
    await userEvent.click(screen.getByRole('link', { name: 'Leave assessment' }));
    expect(getWorkspaceChanges().pending).toBe(true);
    await settle(pending);
    expect(storedResult().resultIdentity?.resultId).toBe(firstAssessmentId);
    expect(storedResult().resultInputs?.output_name).toBe('recorded-assessment');
    await userEvent.click(screen.getByRole('link', { name: 'Return to assessment' }));
    expect(await screen.findByText(`Result ID: ${firstAssessmentId}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByLabelText('Store assessment as')).toHaveValue('unsent-next-assessment');
    expect(screen.getByLabelText('Simulations')).toHaveValue('128');
    expect(submitted).toHaveLength(1);
  });

  it('keeps the completed assessment and submitted settings after a later failed request', async () => {
    resultQueue.push(Promise.resolve(response(assessmentResult())));
    render(<Application />);
    await beginAssessment();
    await screen.findByText(`Result ID: ${firstAssessmentId}`, { exact: true });
    const originalInputs = structuredClone(storedResult().resultInputs);
    resultQueue.push(Promise.resolve({ success: false, data: null, message: 'The null posterior failed verification.', error: null, warnings: ['Review the declared null model.'] }));
    fireEvent.change(screen.getByLabelText('Store assessment as'), { target: { value: 'failed-assessment' } });
    await userEvent.click(screen.getByRole('button', { name: /^Assess QPO candidate$/ }));
    await screen.findByText('The null posterior failed verification.');
    expect(screen.getByText(`Result ID: ${firstAssessmentId}`, { exact: true })).toBeInTheDocument();
    expect(storedResult().resultInputs).toEqual(originalInputs);
    expect(screen.getByText('Recorded assessment advisory.')).toBeInTheDocument();
    expect(screen.getByText('Review the declared null model.')).toBeInTheDocument();
    expect(screen.getByLabelText('Store assessment as')).toHaveValue('failed-assessment');
  });

  it('cancels the tracked worker while preserving the previous assessment', async () => {
    resultQueue.push(Promise.resolve(response(assessmentResult())));
    render(<Application />);
    await beginAssessment();
    await screen.findByText(`Result ID: ${firstAssessmentId}`, { exact: true });
    nextStatus = 'running';
    fireEvent.change(screen.getByLabelText('Store assessment as'), { target: { value: 'cancelled-assessment' } });
    await userEvent.click(screen.getByRole('button', { name: /^Assess QPO candidate$/ }));
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel assessment' }));
    await screen.findByText('The background analysis was cancelled');
    expect(cancellations).toEqual(['assessment-job-2']);
    expect(storedResult().resultIdentity?.resultId).toBe(firstAssessmentId);
    expect(resultRequests).toBe(1);
  });

  it('opens a saved assessment read-only and fences a previously pending completion without resampling', async () => {
    const pending = deferred<ApiResponse<TestResult>>(); resultQueue.push(pending.promise);
    render(<Application />);
    await beginAssessment();
    act(() => restoreResult(assessmentResult(secondAssessmentId)));
    await settle(pending);
    expect(await screen.findByText(`Result ID: ${secondAssessmentId}`, { exact: true })).toBeInTheDocument();
    expect(screen.getByText(/Read-only assessment snapshot/)).toBeInTheDocument();
    expect(screen.getByText('Saved assessment response advisory.')).toBeInTheDocument();
    expect(storedResult().resultIdentity?.resultId).toBe(secondAssessmentId);
    expect(submitted).toHaveLength(1);
  });

  it('keeps historical display-only calibration unverified despite complete saved metadata', async () => {
    const saved = assessmentResult();
    saved.display.export_full_trials_available = false;
    saved.display.full_calibration_verified = false;
    restoreResult(saved);
    render(<Application />);
    expect(await screen.findByRole('region', { name: 'PSD assessment result' })).toBeInTheDocument();
    expect(screen.getByText(/Historical preview/)).toBeInTheDocument();
    expect(screen.getByText(/full.*trial.*unavailable|Only a display snapshot/i)).toBeInTheDocument();
    expect(screen.getByText('Qualified assessment')).toBeInTheDocument();
    expect(screen.queryByText('Complete conditional calibration')).not.toBeInTheDocument();
    expect(screen.getByRole('table', { name: 'Assessment tail estimates' })).toHaveTextContent('Unverified historical estimate');
    expect(submitted).toHaveLength(0);
    expect(resultRequests).toBe(0);
  });

  it('renders both declared model and reference distributions while identifying bounded trial previews', async () => {
    resultQueue.push(Promise.resolve(response(assessmentResult())));
    render(<Application />);
    await beginAssessment();
    await screen.findByRole('region', { name: 'PSD assessment result' });
    expect(screen.getByRole('img', { name: 'Compared PSD models' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Likelihood-ratio calibration' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Highest-outlier calibration' })).toBeInTheDocument();
    expect(screen.getByRole('table', { name: 'Assessment tail estimates' })).toHaveTextContent('8');
    expect(screen.getByText(/4 of 64.*trial/i)).toBeInTheDocument();
    expect(screen.getAllByText(/conditional.*model.*prior/i).length).toBeGreaterThan(0);
    expect(screen.queryByText(/QPO detected|guaranteed convergence/i)).not.toBeInTheDocument();
  });

  it('keeps an observed statistic outside the displayed trial range visible in both reference plots', async () => {
    const saved = assessmentResult();
    saved.observed.lrt = 100; saved.tail.lrt.observed = 100;
    saved.observed.highest_outlier = 80; saved.tail.highest_outlier.observed = 80;
    restoreResult(saved);
    render(<Application />);
    await screen.findByRole('region', { name: 'PSD assessment result' });
    const plots = screen.getAllByLabelText('Rendered assessment plot').map((element) => JSON.parse(element.textContent!) as {
      layout: { xaxis: { range: [number, number] }; shapes: Array<{ x0: number; x1: number }> };
    });
    expect(plots[1].layout.xaxis.range[0]).toBeLessThan(100);
    expect(plots[1].layout.xaxis.range[1]).toBeGreaterThan(100);
    expect(plots[1].layout.shapes[0]).toMatchObject({ x0: 100, x1: 100 });
    expect(plots[2].layout.xaxis.range[0]).toBeLessThan(80);
    expect(plots[2].layout.xaxis.range[1]).toBeGreaterThan(80);
    expect(plots[2].layout.shapes[0]).toMatchObject({ x0: 80, x1: 80 });
    expect(submitted).toHaveLength(0);
  });

  it('shows a finite Monte Carlo upper bound when zero simulations exceed the observation', async () => {
    const saved = assessmentResult();
    saved.tail.lrt.exceedances = 0;
    saved.tail.lrt.estimate = 0;
    saved.tail.lrt.interval = [0, 0.056009];
    restoreResult(saved);
    render(<Application />);
    const table = await screen.findByRole('table', { name: 'Assessment tail estimates' });
    expect(table).toHaveTextContent('0.056009');
    expect(screen.getByText(/Zero exceedances does not mean zero probability/)).toHaveTextContent('finite upper bound');
    expect(screen.queryByText(/infinite significance|QPO detected/i)).not.toBeInTheDocument();
    expect(submitted).toHaveLength(0);
  });

  it('qualifies failed-refit assessments and does not present successful-trial ratios as complete tail estimates', async () => {
    const saved = assessmentResult();
    saved.status = 'incomplete';
    saved.tail.lrt.status = 'incomplete'; saved.tail.highest_outlier.status = 'incomplete';
    saved.tail.lrt.failed_trials = 4; saved.tail.highest_outlier.failed_trials = 4;
    saved.tail.lrt.successful_trials = 60; saved.tail.highest_outlier.successful_trials = 60;
    saved.tail.lrt.estimate = null; saved.tail.highest_outlier.estimate = null;
    saved.failures = [{ index: 12, stage: 'alternative_fit', message: 'Alternative optimizer did not converge.' }];
    saved.display.original_failed_trials = 4;
    restoreResult(saved);
    render(<Application />);
    const table = await screen.findByRole('table', { name: 'Assessment tail estimates' });
    expect(table).toHaveTextContent(/withheld|unavailable/i);
    expect(screen.getByText(/One or more trial fits failed/)).toHaveTextContent('Point tail estimates are withheld');
    await userEvent.click(screen.getByRole('button', { name: 'Recorded failed-trial preview (1 of 4)' }));
    const failures = await screen.findByRole('table', { name: 'Failed assessment trials' });
    expect(failures).toHaveTextContent('12');
    expect(failures).toHaveTextContent('alternative_fit');
    expect(failures).toHaveTextContent('Alternative optimizer did not converge.');
    expect(screen.queryByText(/QPO detected/i)).not.toBeInTheDocument();
    expect(submitted).toHaveLength(0);
  });
});
