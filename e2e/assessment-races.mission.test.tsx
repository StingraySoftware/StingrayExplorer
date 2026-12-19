import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { assessmentApi, type AssessmentInputs } from '@/api/assessmentApi';
import { PSD_ASSESSMENT_DRAFT_KEY } from '@/api/assessmentDraft';
import { PSD_ASSESSMENT_ANALYSIS_LABEL } from '@/api/assessmentSession';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { BackendStatusProvider } from '@/context/BackendContext';
import PSDAssessmentWorkbench from '@/components/modeling/PSDAssessmentWorkbench';
import snapshot from '@/test/rxteAssessment.json';
import { modelingBackend } from './modelingBackend';

const backend = modelingBackend('tests.serve_assessment_forms');
const clients: QueryClient[] = [];
let catalog: AssessmentInputs;
let submittedBefore = 0;

async function submissions(): Promise<Record<string, unknown>[]> {
  return JSON.parse(await backend.command('submissions')) as Record<string, unknown>[];
}

beforeAll(async () => { await backend.start(); }, 180_000);
beforeEach(async () => {
  const response = await assessmentApi.listInputs();
  if (!response.success || !response.data) throw new Error(response.message);
  catalog = response.data;
  submittedBefore = (await submissions()).length;
});
afterEach(() => {
  cleanup();
  for (const client of clients.splice(0)) client.clear();
  publishBackendEpoch(null, true);
});
afterAll(async () => { await backend.stop(); });

function renderApplication() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter initialEntries={['/assessment']}><Routes>
        <Route path="/assessment" element={<><Link to="/other">Leave assessment</Link><PSDAssessmentWorkbench /></>} />
        <Route path="/other" element={<Link to="/assessment">Return to assessment</Link>} />
      </Routes></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

const assess = () => screen.getByRole('button', { name: /^Assess QPO candidate$/ });
const stored = () => savedAnalyses()[PSD_ASSESSMENT_ANALYSIS_LABEL];

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function choose(label: string, name: string) {
  const control = await screen.findByRole('combobox', { name: label });
  await waitFor(() => expect(control).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(control);
  await userEvent.click(await screen.findByRole('option', { name }));
}

async function selectInputs(name: string) {
  await choose('Null continuum fit', 'null_fit');
  await choose('Continuum plus Lorentzian fit', 'alternative_fit');
  await choose('Null posterior', 'null_posterior');
  change('Store assessment as', name);
  change('Simulations', '32');
  change('Random seed', '42');
  change('Maximum iterations', '100');
  change('Deterministic starts', '2');
  await waitFor(() => expect(assess()).toBeEnabled());
}

async function holdAssessment(name: string) {
  await selectInputs(name);
  expect(await backend.command('hold-result')).toBe('armed');
  const held = backend.nextControlLine();
  await userEvent.click(assess());
  await act(async () => { expect(await held).toMatch(/^held [0-9a-f-]+ 200$/); });
  expect(getWorkspaceChanges().pending).toBe(true);
}

async function releaseAssessment() {
  await act(async () => {
    expect(await backend.command('release')).toBe('released');
    await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false), { timeout: 60_000 });
  });
}

async function realProduct(name: string) {
  const catalogue = await assessmentApi.listAssessments();
  const entry = catalogue.data?.find(item => item.name === name);
  if (!entry?.result_id) throw new Error(`Missing actual stored assessment ${name}: ${catalogue.message}`);
  const response = await assessmentApi.getAssessment(name, entry.result_id);
  if (!response.success || !response.data) throw new Error(response.message);
  return response.data;
}

function restoreRealResult() {
  // Verified native capture from the M82 observation, with its original
  // parent IDs, numerical arrays, scientific warnings and tail estimates.
  restoreAnalyses({ [PSD_ASSESSMENT_ANALYSIS_LABEL]: { ...snapshot.assessment, stale: true } });
}

async function noNewSubmission() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(await submissions()).toHaveLength(submittedBefore);
  expect(getWorkspaceChanges().pending).toBe(false);
}

describe('real RXTE assessment authority and continuity', () => {
  it.each(['null fit', 'alternative fit', 'posterior'] as const)('discards a held worker completion after ABA change of %s', async parent => {
    const name = `aba-${parent.replaceAll(' ', '-')}`;
    renderApplication();
    try {
      await holdAssessment(name);
      if (parent === 'null fit') {
        await choose('Null continuum fit', 'peer_null_fit');
        await choose('Null continuum fit', 'null_fit');
        await choose('Null posterior', 'null_posterior');
      } else if (parent === 'alternative fit') {
        await choose('Continuum plus Lorentzian fit', 'fixed_template');
        await choose('Continuum plus Lorentzian fit', 'alternative_fit');
      } else {
        await choose('Null posterior', 'Select the null posterior');
        await choose('Null posterior', 'null_posterior');
      }
      await releaseAssessment();
      const product = await realProduct(name);
      expect(stored()).toBeUndefined();
      expect(screen.queryByText(`Result ID: ${product.result_id}`, { exact: true })).not.toBeInTheDocument();
      expect(await submissions()).toHaveLength(submittedBefore + 1);
    } finally { await backend.command('release'); }
  }, 150_000);

  it.each(['null_fit', 'alternative_fit', 'null_posterior'] as const)('discard held completion when refresh discovers a real same-name replacement of %s', async parent => {
    const name = `replaced-${parent}`;
    const original = parent === 'null_posterior' ? catalog.posteriors.find(item => item.name === parent) : catalog.fits.find(item => item.name === parent);
    expect(original?.eligible).toBe(true);
    renderApplication();
    let replaced = false;
    try {
      await holdAssessment(name);
      const replacementId = await backend.command(`replace ${parent}`);
      replaced = true;
      expect(replacementId).not.toBe(original!.result_id);
      await userEvent.click(screen.getByRole('button', { name: 'Refresh inputs' }));
      await screen.findByText(/Saved .* unavailable in the current backend/);
      await releaseAssessment();
      expect(stored()).toBeUndefined();
      expect(await submissions()).toHaveLength(submittedBefore + 1);
    } finally {
      await backend.command('release');
      if (replaced) expect(await backend.command(`restore ${parent}`)).toBe(original!.result_id);
    }
  }, 180_000);

  it('does not submit from the old valid DOM immediately after a genuine saved assessment is restored', async () => {
    renderApplication();
    await selectInputs('obsolete-dom');
    const old = assess();
    expect(old).toBeEnabled();
    act(() => {
      // The untouched fields still belong to the old committed render.
      restoreRealResult();
      expect(old).toBeEnabled();
      expect(screen.queryByText(`Result ID: ${snapshot.assessment.resultIdentity.resultId}`, { exact: true })).not.toBeInTheDocument();
      fireEvent.click(old);
    });
    await noNewSubmission();
    expect(stored().resultIdentity?.resultId).toBe(snapshot.assessment.resultIdentity.resultId);
    const restoredButton = assess();
    expect(restoredButton).toBeEnabled();
    act(() => {
      restoreWorkspaceSession({ version: 1, fields: {
        [PSD_ASSESSMENT_DRAFT_KEY]: {
          nullFit: '', alternativeFit: '', posterior: '', outputName: 'restored-project-draft',
          simulations: '32', seed: '101', maxIterations: '100', starts: '2',
        },
      } });
      restoreAnalyses({});
      expect(restoredButton).toBeEnabled();
      expect(screen.getByLabelText('Store assessment as')).toHaveValue('obsolete-dom');
      fireEvent.click(restoredButton);
    });
    await noNewSubmission();
    expect(stored()).toBeUndefined();
  });

  it('does not submit from the old valid DOM before an externally changed persisted draft commits', async () => {
    renderApplication();
    await selectInputs('obsolete-draft');
    const old = assess();
    const draft = workspaceSession().fields[PSD_ASSESSMENT_DRAFT_KEY] as Record<string, unknown>;
    act(() => {
      setWorkspaceFields({ [PSD_ASSESSMENT_DRAFT_KEY]: { ...draft, simulations: '31' } });
      expect(screen.getByLabelText('Simulations')).toHaveValue('32');
      expect(old).toBeEnabled();
      fireEvent.click(old);
    });
    await noNewSubmission();
    expect(screen.getByLabelText('Simulations')).toHaveValue('31');
    expect(assess()).toBeDisabled();
  });

  it('discards a real held completion across a transient same-generation readiness change', async () => {
    renderApplication();
    try {
      await holdAssessment('same-generation-transition');
      const current = captureBackendEpoch();
      expect(current.isReady).toBe(true);
      act(() => {
        publishBackendEpoch(current.generation, false);
        publishBackendEpoch(current.generation, true);
      });
      await releaseAssessment();
      const product = await realProduct('same-generation-transition');
      expect(stored()).toBeUndefined();
      expect(screen.queryByText(`Result ID: ${product.result_id}`, { exact: true })).not.toBeInTheDocument();
    } finally { await backend.command('release'); }
  }, 150_000);

  it('does not submit from old committed DOM during a same-generation readiness change', async () => {
    renderApplication();
    await selectInputs('obsolete-readiness');
    const old = assess();
    const current = captureBackendEpoch();
    expect(current.isReady).toBe(true);
    act(() => {
      publishBackendEpoch(current.generation, false);
      publishBackendEpoch(current.generation, true);
      expect(old).toBeEnabled();
      fireEvent.click(old);
    });
    await noNewSubmission();
    expect(stored()).toBeUndefined();
  });

  it('finishes while the route is away and restores actual result and unsent draft on return', async () => {
    renderApplication();
    try {
      await holdAssessment('route-away');
      change('Store assessment as', 'unsent-next-assessment');
      change('Simulations', '128');
      await userEvent.click(screen.getByRole('link', { name: 'Leave assessment' }));
      expect(getWorkspaceChanges().pending).toBe(true);
      await releaseAssessment();
      const product = await realProduct('route-away');
      expect(stored().resultIdentity?.resultId).toBe(product.result_id);
      expect(stored().resultInputs?.output_name).toBe('route-away');
      await userEvent.click(screen.getByRole('link', { name: 'Return to assessment' }));
      expect(await screen.findByText(`Result ID: ${product.result_id}`, { exact: true })).toBeVisible();
      expect(screen.getByLabelText('Store assessment as')).toHaveValue('unsent-next-assessment');
      expect(screen.getByLabelText('Simulations')).toHaveValue('128');
      expect(await submissions()).toHaveLength(submittedBefore + 1);
      // Plotly is the production component, with the actual calibrated powers.
      expect(screen.getByRole('img', { name: 'Compared PSD models' })).toBeVisible();
      expect(screen.getByRole('img', { name: 'Likelihood-ratio calibration' })).toBeVisible();
      expect(screen.getByRole('img', { name: 'Highest-outlier calibration' })).toBeVisible();
      expect(screen.getByRole('table', { name: 'Assessment tail estimates' })).toHaveTextContent(String(product.tail.lrt.exceedances));
      expect(screen.getByText(/32 of 32 trials/)).toBeVisible();
    } finally { await backend.command('release'); }
  }, 150_000);

  it('keeps the previous actual result and input settings after a duplicate-name refusal and queued worker cancellation', async () => {
    renderApplication();
    await selectInputs('prior-scientific-assessment');
    await userEvent.click(assess());
    await screen.findByText('Recorded assessment: prior-scientific-assessment', {}, { timeout: 120_000 });
    const prior = await realProduct('prior-scientific-assessment');
    const originalInputs = structuredClone(stored().resultInputs);
    const originalWarnings = structuredClone(stored().warnings);
    const measuredAdvisory = prior.warnings.find(warning => warning.includes('resolution'));
    expect(measuredAdvisory).toBeDefined();
    change('Random seed', '101');
    await userEvent.click(assess());
    await screen.findByText(/An analysis already uses that name/);
    expect(stored().resultIdentity?.resultId).toBe(prior.result_id);
    expect(stored().resultInputs).toEqual(originalInputs);
    expect(stored().warnings).toEqual(originalWarnings);
    expect(screen.getAllByText(measuredAdvisory!).length).toBeGreaterThan(0);
    expect((await realProduct(prior.name)).result_id).toBe(prior.result_id);
    expect(await backend.command('reserve-worker-memory')).toBe('memory reserved');
    try {
      change('Store assessment as', 'cancelled-scientific-assessment');
      await userEvent.click(assess());
      await userEvent.click(await screen.findByRole('button', { name: 'Cancel assessment' }));
      await screen.findByText('The background analysis was cancelled');
      expect(stored().resultIdentity?.resultId).toBe(prior.result_id);
      expect(stored().resultInputs).toEqual(originalInputs);
      expect(stored().warnings).toEqual(originalWarnings);
      const entries = (await assessmentApi.listAssessments()).data;
      expect(entries?.some(item => item.name === 'cancelled-scientific-assessment')).toBe(false);
      expect(await submissions()).toHaveLength(submittedBefore + 3);
    } finally { expect(await backend.command('release-worker-memory')).toBe('memory released'); }
  }, 150_000);

  it('opens a genuine saved assessment read-only while a completed worker response is held', async () => {
    renderApplication();
    try {
      await holdAssessment('obsolete-live-result');
      act(restoreRealResult);
      await releaseAssessment();
      const product = await realProduct('obsolete-live-result');
      expect(product.result_id).not.toBe(snapshot.assessment.resultIdentity.resultId);
      expect(await screen.findByText(`Result ID: ${snapshot.assessment.resultIdentity.resultId}`, { exact: true })).toBeVisible();
      expect(screen.getByText(/Read-only assessment snapshot/)).toBeVisible();
      expect(stored().resultIdentity?.resultId).toBe(snapshot.assessment.resultIdentity.resultId);
      expect(await submissions()).toHaveLength(submittedBefore + 1);
    } finally { await backend.command('release'); }
  }, 150_000);

  it('ignores a completed old response when the real backend lifecycle restarts', async () => {
    renderApplication();
    await holdAssessment('old-backend-assessment');
    // Closing the old service releases its real completed response. The
    // renderer receives the actual stopping/starting/ready generations.
    await act(async () => { await backend.restart(); });
    await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false), { timeout: 60_000 });
    expect(stored()).toBeUndefined();
    expect(await submissions()).toHaveLength(0);
    expect((await screen.findAllByText(/Saved .* unavailable in the current backend/)).length).toBeGreaterThan(0);
  }, 240_000);
});
