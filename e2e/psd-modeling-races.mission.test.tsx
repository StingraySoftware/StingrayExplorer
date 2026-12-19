import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { modelingApi, type PSDFitResult } from '@/api/modelingApi';
import { posteriorApi, type PSDPosteriorView } from '@/api/posteriorApi';
import { PSD_FIT_ANALYSIS_LABEL } from '@/api/modelingSession';
import { PSD_POSTERIOR_ANALYSIS_LABEL } from '@/api/posteriorSession';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { BackendStatusProvider } from '@/context/BackendContext';
import PSDModelingWorkbench from '@/components/modeling/PSDModelingWorkbench';
import PSDMCMCWorkbench from '@/components/modeling/PSDMCMCWorkbench';
import { modelingBackend } from './modelingBackend';

const backend = modelingBackend('tests.serve_modeling_forms');
const clients: QueryClient[] = [];
const original = 'original-averaged-psd';
const peer = 'original-averaged-peer';
const originalFit = 'stored-fit-a';
const peerFit = 'stored-fit-b';
let baseline: { fit: number; sample: number };
let adequate: PSDPosteriorView | undefined;
let short: PSDPosteriorView | undefined;

type Kind = 'fit' | 'sample';
const labels = { fit: PSD_FIT_ANALYSIS_LABEL, sample: PSD_POSTERIOR_ANALYSIS_LABEL };
const sourceLabels = { fit: 'Stored power spectrum', sample: 'Stored fit' };
const outputLabels = { fit: 'Store fit as', sample: 'Store posterior as' };
const goLabels = { fit: 'Fit PSD', sample: 'Sample posterior' };

beforeAll(async () => { await backend.start(); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });
beforeEach(async () => {
  const requests = JSON.parse(await backend.command('submissions')) as Record<Kind, unknown[]>;
  baseline = { fit: requests.fit.length, sample: requests.sample.length };
});
afterEach(async () => {
  cleanup();
  for (const client of clients.splice(0)) client.clear();
  expect(await backend.command('reset-hold')).toBe('reset');
});

function Application({ kind }: { kind: Kind }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return <QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter initialEntries={['/analysis']}><Routes>
        <Route path="/analysis" element={<><Link to="/other">Leave analysis</Link>{kind === 'fit' ? <PSDModelingWorkbench /> : <PSDMCMCWorkbench />}</>} />
        <Route path="/other" element={<Link to="/analysis">Return to analysis</Link>} />
      </Routes></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>;
}
function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}
async function choose(kind: Kind, name: string) {
  const select = await screen.findByRole('combobox', { name: sourceLabels[kind] });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(select);
  await userEvent.click(await screen.findByRole('option', { name: new RegExp('^' + name + ' ') }));
}
async function configure(kind: Kind, name: string) {
  await choose(kind, kind === 'fit' ? original : originalFit);
  change(outputLabels[kind], name);
  if (kind === 'sample') {
    await userEvent.click(screen.getByRole('button', { name: 'Use fit bounds as uniform priors' }));
    for (const [label, value] of Object.entries({
      Walkers: '4', 'Warmup steps': '20', 'Retained steps': '40',
      'Predictive draws': '32', 'Random seed': '42',
    })) change(label, value);
  }
  await waitFor(() => expect(screen.getByRole('button', { name: goLabels[kind] })).toBeEnabled());
}
async function held(kind: Kind) {
  expect(await backend.command(`${kind}-result`)).toBe(`armed ${kind}-result`);
  const waiting = backend.nextControlLine();
  await userEvent.click(screen.getByRole('button', { name: goLabels[kind] }));
  expect(await waiting).toBe(`held ${kind}-result 200`);
  expect(getWorkspaceChanges().pending).toBe(true);
}
async function release() {
  expect(await backend.command('release')).toBe('released');
  await waitFor(() => expect(getWorkspaceChanges().pending).toBe(false), { timeout: 20_000 });
}
async function submitted(kind: Kind) {
  const requests = JSON.parse(await backend.command('submissions')) as Record<Kind, unknown[]>;
  return requests[kind].length - baseline[kind];
}
async function actualFit(name: string) {
  const listed = (await posteriorApi.listFits()).data?.find(row => row.name === name);
  if (!listed?.result_id) throw new Error('Missing actual fit ' + name);
  const result = await modelingApi.getFit(name, listed.result_id);
  if (!result.data) throw new Error(result.message);
  return result.data;
}
async function actualPosterior(name: string) {
  const listed = (await posteriorApi.listPosteriors()).data?.find(row => row.name === name);
  if (!listed?.result_id) throw new Error('Missing actual posterior ' + name);
  const result = await posteriorApi.getPosterior(name, listed.result_id);
  if (!result.data) throw new Error(result.message);
  return result.data;
}
async function referencePosterior() {
  if (!adequate) {
    expect(await backend.command('make-reference-posterior')).toBe('reference-ready');
    adequate = await actualPosterior('reference-posterior');
    expect(adequate.diagnostics.status).toBe('adequate');
    expect(adequate.diagnostics.reliable).toBe(true);
  }
  return adequate;
}
function stored(kind: Kind) { return savedAnalyses()[labels[kind]]; }
function restore(kind: Kind, result: PSDFitResult | PSDPosteriorView) {
  act(() => restoreAnalyses({ [labels[kind]]: {
    result,
    resultInputs: result.settings.requested,
    resultIdentity: { resultId: result.result_id, backendSessionId: result.backend_session_id,
      backendGeneration: captureBackendEpoch().generation, completedAt: result.created_at },
    warnings: [], stale: true,
  } }));
}
async function run(kind: Kind, name: string) {
  await userEvent.click(screen.getByRole('button', { name: goLabels[kind] }));
  await waitFor(() => expect(stored(kind)?.result).toMatchObject({ name }), { timeout: 40_000 });
  const result = stored(kind).result as PSDFitResult | PSDPosteriorView;
  expect(await screen.findByText(`Result ID: ${result.result_id}`, { exact: true })).toBeInTheDocument();
  return result;
}

for (const kind of ['fit', 'sample'] as const) {
  describe(`measured ${kind} response authority`, () => {
    it.each(['replacement', 'aba'] as const)('rejects a pending result after parent %s', async transition => {
      render(<Application kind={kind} />);
      await configure(kind, `${kind}-race-${transition}`);
      await held(kind);
      await choose(kind, kind === 'fit' ? peer : peerFit);
      if (transition === 'aba') await choose(kind, kind === 'fit' ? original : originalFit);
      await release();
      expect(stored(kind)).toBeUndefined();
      expect(await submitted(kind)).toBe(1);
    }, 60_000);

    it('records a valid completion while away and restores the unsent draft after cache eviction', async () => {
      render(<Application kind={kind} />);
      const name = `${kind}-away`;
      await configure(kind, name);
      await held(kind);
      const final = kind === 'fit' ? await actualFit(name) : await actualPosterior(name);
      if (kind === 'sample') short = final as PSDPosteriorView;
      await userEvent.click(screen.getByRole('link', { name: 'Leave analysis' }));
      expect(getWorkspaceChanges().pending).toBe(true);
      await release();
      expect(stored(kind)?.resultIdentity?.resultId).toBe(final.result_id);
      await userEvent.click(screen.getByRole('link', { name: 'Return to analysis' }));
      expect(await screen.findByText(`Result ID: ${final.result_id}`, { exact: true })).toBeInTheDocument();
      expect(screen.getByLabelText(outputLabels[kind])).toHaveValue(name);
      expect(await submitted(kind)).toBe(1);
    }, 60_000);

    it('retains a pending request when the unchanged catalog reloads before completion', async () => {
      render(<Application kind={kind} />);
      const name = `${kind}-return`;
      await configure(kind, name);
      await held(kind);
      const final = kind === 'fit' ? await actualFit(name) : await actualPosterior(name);
      await userEvent.click(screen.getByRole('link', { name: 'Leave analysis' }));
      await userEvent.click(screen.getByRole('link', { name: 'Return to analysis' }));
      await screen.findByRole('combobox', { name: sourceLabels[kind] });
      expect(getWorkspaceChanges().pending).toBe(true);
      await release();
      expect(stored(kind)?.resultIdentity?.resultId).toBe(final.result_id);
      expect(await screen.findByText(`Result ID: ${final.result_id}`, { exact: true })).toBeVisible();
      expect(await submitted(kind)).toBe(1);
    }, 60_000);

    it('fences a genuine old result during a same-generation backend transition', async () => {
      render(<Application kind={kind} />);
      await configure(kind, `${kind}-obsolete`);
      await held(kind);
      const generation = captureBackendEpoch().generation;
      act(() => { publishBackendEpoch(generation, false); publishBackendEpoch(generation, true); });
      await release();
      expect(stored(kind)).toBeUndefined();
    }, 60_000);

    it('keeps a completed result and exact submitted metadata after a real no-overwrite refusal', async () => {
      render(<Application kind={kind} />);
      const name = `${kind}-keep`;
      await configure(kind, name);
      const result = await run(kind, name);
      const frozen = structuredClone(stored(kind)?.resultInputs);
      if (kind === 'fit') change('Noise level starting value', '3');
      else change('Random seed', '43');
      await userEvent.click(screen.getByRole('button', { name: goLabels[kind] }));
      expect((await screen.findAllByText(/already uses that (?:output )?name/i, {}, { timeout: 20_000 })).length).toBeGreaterThan(0);
      expect(stored(kind)?.resultIdentity?.resultId).toBe(result.result_id);
      expect(stored(kind)?.resultInputs).toEqual(frozen);
      expect(await submitted(kind)).toBe(2);
    }, 60_000);

    it('keeps an actual saved snapshot and fences a pending older completion without resubmitting', async () => {
      const saved = kind === 'fit' ? await actualFit('stored-fit-b') : await referencePosterior();
      render(<Application kind={kind} />);
      await configure(kind, `${kind}-pending-restore`);
      await held(kind);
      restore(kind, saved);
      await release();
      expect(await screen.findByText(`Result ID: ${saved.result_id}`, { exact: true })).toBeInTheDocument();
      expect(stored(kind)?.resultIdentity?.resultId).toBe(saved.result_id);
      expect(screen.getByText(kind === 'fit' ? /previous backend session and is read-only/ : /Read-only posterior snapshot/)).toBeVisible();
      expect(await submitted(kind)).toBe(1);
    }, 90_000);
  });
}

it('prevents an old valid sample callback during the real backend epoch transition', async () => {
  render(<Application kind="sample" />);
  await configure('sample', 'obsolete-click');
  const button = screen.getByRole('button', { name: 'Sample posterior' });
  const generation = captureBackendEpoch().generation;
  act(() => { publishBackendEpoch(generation, false); publishBackendEpoch(generation, true); fireEvent.click(button); });
  expect(await submitted('sample')).toBe(0);
  expect(stored('sample')).toBeUndefined();
  expect(getWorkspaceChanges().pending).toBe(false);
});

it('cancels the actual sampler worker and preserves its prior result', async () => {
  render(<Application kind="sample" />);
  await configure('sample', 'sample-before-cancel');
  const prior = await run('sample', 'sample-before-cancel');
  change('Store posterior as', 'sample-cancelled');
  change('Walkers', '8'); change('Retained steps', '4000');
  await userEvent.click(screen.getByRole('button', { name: 'Sample posterior' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Cancel sampling' }, { timeout: 20_000 }));
  await screen.findByText('The background analysis was cancelled', {}, { timeout: 30_000 });
  expect(stored('sample')?.resultIdentity?.resultId).toBe(prior.result_id);
  expect((await posteriorApi.listPosteriors()).data?.some(row => row.name === 'sample-cancelled')).toBe(false);
}, 90_000);

it('opens an actual saved fit without issuing a new fit and renders measured curves', async () => {
  const saved = await actualFit('stored-fit-b');
  render(<Application kind="fit" />);
  const select = await screen.findByRole('combobox', { name: sourceLabels.fit });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  restore('fit', saved);
  expect(await screen.findByText(`Result ID: ${saved.result_id}`, { exact: true })).toBeInTheDocument();
  expect(screen.getByText(/previous backend session and is read-only/)).toBeInTheDocument();
  const plot = screen.getByRole('img', { name: 'PSD fit model and components' });
  await waitFor(() => expect(plot.querySelector('.js-plotly-plot')).not.toBeNull(), { timeout: 20_000 });
  expect(await submitted('fit')).toBe(0);
});

it('retains provisional qualifications for a saved actual short posterior', async () => {
  if (!short) short = await actualPosterior('sample-before-cancel');
  expect(short.diagnostics.status).toBe('insufficient');
  render(<Application kind="sample" />);
  const select = await screen.findByRole('combobox', { name: sourceLabels.sample });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  restore('sample', short);
  expect(await screen.findByRole('region', { name: 'PSD posterior result' })).toBeInTheDocument();
  expect(screen.getByText('Qualified sampling result')).toBeInTheDocument();
  expect(screen.getByText('Provisional sample quantiles')).toBeInTheDocument();
  expect(screen.queryByText('Conditional posterior quantiles')).not.toBeInTheDocument();
  expect(screen.getByText(/R-hat is not computed from ensemble walkers/)).toBeInTheDocument();
  expect(await submitted('sample')).toBe(0);
});

it('displays actual adequate posterior predictive bands and bounded previews without overclaiming convergence', async () => {
  const saved = await referencePosterior();
  render(<Application kind="sample" />);
  const select = await screen.findByRole('combobox', { name: sourceLabels.sample });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  restore('sample', saved);
  expect(await screen.findByText('Adequate sampling diagnostics')).toBeInTheDocument();
  expect(screen.getByText('Conditional posterior quantiles')).toBeInTheDocument();
  expect(screen.getByText(/observed-power predictive bands also include Gamma measurement scatter/)).toBeInTheDocument();
  expect(saved.posterior_samples.length).toBeLessThan(saved.display.original_draws);
  expect(screen.getByText(new RegExp(`${saved.posterior_samples.length.toLocaleString()} of ${saved.display.original_draws.toLocaleString()} draws`))).toHaveTextContent('Recorded summaries were computed from the complete retained chain.');
  const container = screen.getByRole('img', { name: 'Posterior predictive spectrum' });
  await waitFor(() => {
    const plot = container.querySelector<HTMLElement & { data: unknown[] }>('.js-plotly-plot');
    expect(plot?.data).toEqual(expect.arrayContaining([
      expect.objectContaining({ name: 'Mean-model uncertainty interval', y: saved.predictive.mean_model_quantiles.at(-1) }),
      expect.objectContaining({ name: 'Observed-power predictive interval', y: saved.predictive.observed_power_quantiles.at(-1) }),
    ]));
  }, { timeout: 20_000 });
  expect(screen.getByRole('img', { name: 'Posterior traces' })).toBeInTheDocument();
  expect(screen.getByRole('img', { name: 'Posterior marginals' })).toBeInTheDocument();
  expect(screen.getByRole('img', { name: 'Posterior correlation' })).toBeInTheDocument();
  expect(screen.queryByText(/Sampling converged/)).not.toBeInTheDocument();
}, 60_000);

it.each([true, false])('keeps a historical measured posterior provisional when full chain verification is absent (%s export)', async exportable => {
  const actual = await referencePosterior();
  const historical = structuredClone(actual);
  historical.display.full_chain_diagnostics_verified = false;
  historical.display.export_full_chain_available = exportable;
  render(<Application kind="sample" />);
  const select = await screen.findByRole('combobox', { name: sourceLabels.sample });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  restore('sample', historical);
  expect(await screen.findByText(/Historical preview: full-chain diagnostics are unavailable or unverified/)).toBeInTheDocument();
  expect(screen.getByText('Qualified sampling result')).toBeInTheDocument();
  expect(screen.getByText('Provisional sample quantiles')).toBeInTheDocument();
  expect(screen.queryByText('Adequate sampling diagnostics')).not.toBeInTheDocument();
  if (!exportable) {
    expect(screen.getByText(/Only a display snapshot is available/)).toBeInTheDocument();
    expect(screen.getByText(/It does not contain the full posterior chain/)).toBeInTheDocument();
  }
  expect(await submitted('sample')).toBe(0);
});

it('rejects an old sample result when a real fit and its source are replaced with a different measured record', async () => {
  render(<Application kind="sample" />);
  await configure('sample', 'sample-replaced-fit');
  await held('sample');
  const old = await actualPosterior('sample-replaced-fit');
  expect(await backend.command('replace-fit')).toBe('replaced');
  await userEvent.click(screen.getByRole('button', { name: 'Refresh fits' }));
  await screen.findByText(/Saved fit unavailable in the current backend/);
  await release();
  expect(stored('sample')).toBeUndefined();
  expect(screen.queryByText(`Result ID: ${old.result_id}`, { exact: true })).not.toBeInTheDocument();
}, 60_000);

it('rejects an old fit when the same spectrum name is replaced by another measured selection', async () => {
  render(<Application kind="fit" />);
  await configure('fit', 'fit-replaced-spectrum');
  await held('fit');
  const old = await actualFit('fit-replaced-spectrum');
  expect(await backend.command('replace-spectrum')).toBe('replaced');
  await userEvent.click(screen.getByRole('button', { name: 'Refresh spectra' }));
  await screen.findByText('Saved source unavailable in the current backend');
  await release();
  expect(stored('fit')).toBeUndefined();
  expect(screen.queryByText(`Result ID: ${old.result_id}`, { exact: true })).not.toBeInTheDocument();
}, 60_000);
