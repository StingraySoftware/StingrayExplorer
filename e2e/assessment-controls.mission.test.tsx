import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { assessmentApi, type AssessmentFitInput, type AssessmentInputs, type AssessmentPosteriorInput } from '@/api/assessmentApi';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { PSD_ASSESSMENT_WORKSPACE_KEY } from '@/api/assessmentSession';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { BackendStatusProvider } from '@/context/BackendContext';
import PSDAssessmentWorkbench from '@/components/modeling/PSDAssessmentWorkbench';
import { modelingBackend } from './modelingBackend';

const backend = modelingBackend('tests.serve_assessment_forms');
const clients: QueryClient[] = [];
let catalog: AssessmentInputs;
let nullFit: AssessmentFitInput;
let alternativeFit: AssessmentFitInput;
let posterior: AssessmentPosteriorInput;
let submissionsBefore = 0;

async function submissions(): Promise<Record<string, unknown>[]> {
  return JSON.parse(await backend.command('submissions')) as Record<string, unknown>[];
}

beforeAll(async () => {
  await backend.start();
  const response = await assessmentApi.listInputs();
  if (!response.success || !response.data) throw new Error(response.message);
  catalog = response.data;
  const fit = catalog.fits.find(item => item.name === 'null_fit');
  const alternative = catalog.fits.find(item => item.name === 'alternative_fit');
  const chain = catalog.posteriors.find(item => item.name === 'null_posterior');
  if (!fit?.eligible || !alternative?.eligible || !chain?.eligible) throw new Error('Missing measured RXTE assessment inputs');
  nullFit = fit;
  alternativeFit = alternative;
  posterior = chain;
}, 180_000);
beforeEach(async () => { submissionsBefore = (await submissions()).length; });
afterEach(() => {
  cleanup();
  for (const client of clients.splice(0)) client.clear();
});
afterAll(async () => {
  await backend.stop();
  publishBackendEpoch(null, true);
});

function renderWorkbench() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><PSDAssessmentWorkbench /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function open(label: string) {
  const control = await screen.findByRole('combobox', { name: label });
  await waitFor(() => expect(control).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(control);
}

async function choose(label: string, name: string) {
  await open(label);
  await userEvent.click(await screen.findByRole('option', { name, exact: true }));
}

const assessButton = () => screen.getByRole('button', { name: /^Assess QPO candidate$/ });

async function selectInputs() {
  await choose('Null continuum fit', nullFit.name);
  await choose('Continuum plus Lorentzian fit', alternativeFit.name);
  await choose('Null posterior', posterior.name);
  await waitFor(() => expect(assessButton()).toBeEnabled());
}

async function noSubmission() {
  expect(await submissions()).toHaveLength(submissionsBefore);
}

function setProtocol(simulations = '32', iterations = '100', starts = '2') {
  change('Simulations', simulations);
  change('Random seed', '42');
  change('Maximum iterations', iterations);
  change('Deterministic starts', starts);
  change('Store assessment as', 'valid-assessment');
}

function restoredFitValue(fit: AssessmentFitInput) {
  return JSON.stringify([fit.name, fit.result_id, fit.backend_session_id,
    fit.parent?.name, fit.parent?.result_id, fit.parent?.backend_session_id]);
}

describe('real RXTE PSD assessment controls', () => {
  it('requires an intentional selection of three scientific parents and displays their measured-source advisory', async () => {
    renderWorkbench();
    const assess = await screen.findByRole('button', { name: /^Assess QPO candidate$/ });
    expect(assess).toBeDisabled();
    await choose('Null continuum fit', nullFit.name);
    expect(assess).toBeDisabled();
    await choose('Continuum plus Lorentzian fit', alternativeFit.name);
    expect(assess).toBeDisabled();
    await choose('Null posterior', posterior.name);
    expect(assess).toBeEnabled();
    const advisory = nullFit.warnings.find(message => message.includes('resolution'));
    expect(advisory).toBeDefined();
    expect(screen.getAllByText(advisory!).length).toBeGreaterThan(0);
    await noSubmission();
  });

  it('shows actual catalogue eligibility reasons for a withdrawn spectrum and an inadequate posterior', async () => {
    const withdrawn = catalog.fits.find(item => item.name === 'withdrawn_null_fit');
    const short = catalog.posteriors.find(item => item.name === 'short_posterior');
    expect(withdrawn?.eligible).toBe(false);
    expect(short?.eligible).toBe(false);
    expect(withdrawn?.reason).toMatch(/spectrum/i);
    expect(short?.reason).toMatch(/adequate sampling diagnostics/i);
    renderWorkbench();
    await choose('Null continuum fit', nullFit.name);
    await open('Null continuum fit');
    expect(await screen.findByRole('option', { name: `${withdrawn!.name} — ${withdrawn!.reason}` })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    await choose('Continuum plus Lorentzian fit', alternativeFit.name);
    await open('Null posterior');
    expect(await screen.findByRole('option', { name: `${short!.name} — ${short!.reason}` })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    expect(assessButton()).toBeDisabled();
    await noSubmission();
  });

  it('submits the exact genuine identities and protocol to the worker without refitting a different band', async () => {
    renderWorkbench();
    await selectInputs();
    change('Store assessment as', '  tested-candidate  ');
    change('Simulations', '64');
    change('Random seed', '139');
    change('Maximum iterations', '700');
    change('Deterministic starts', '4');
    await userEvent.click(assessButton());
    const expected = {
      null_fit_name: nullFit.name, expected_null_fit_id: nullFit.result_id,
      alternative_fit_name: alternativeFit.name, expected_alternative_fit_id: alternativeFit.result_id,
      posterior_name: posterior.name, expected_posterior_id: posterior.result_id,
      output_name: 'tested-candidate', simulations: 64, seed: 139, max_iterations: 700, starts: 4,
    };
    await screen.findByText('Recorded assessment: tested-candidate', {}, { timeout: 120_000 });
    expect((await submissions()).slice(submissionsBefore)).toEqual([{ ...expected, background: true }]);
    const stored = await assessmentApi.listAssessments();
    const candidate = stored.data?.find(item => item.name === expected.output_name);
    if (!candidate?.result_id) throw new Error(stored.message);
    const result = (await assessmentApi.getAssessment(candidate.name, candidate.result_id)).data;
    expect(result?.null_fit.result_id).toBe(nullFit.result_id);
    expect(result?.alternative_fit.result_id).toBe(alternativeFit.result_id);
    expect(result?.null_posterior.result_id).toBe(posterior.result_id);
    expect(result?.freq).toHaveLength(nullFit.n_bins);
    expect(result?.source_spectrum).toEqual(nullFit.parent);
    expect(result?.settings.requested).toEqual(expected);
  }, 150_000);

  it.each([
    { field: 'simulations', invalid: [['Simulations', ''], ['Simulations', '31'], ['Simulations', '2049'], ['Simulations', '64.5'], ['Simulations', 'Infinity']] },
    { field: 'seed and iterations', invalid: [['Random seed', '-1'], ['Random seed', '4294967296'], ['Random seed', '1.5'], ['Random seed', 'NaN'],
      ['Maximum iterations', '19'], ['Maximum iterations', '3001'], ['Maximum iterations', '20.1']] },
    { field: 'starts and name', invalid: [['Deterministic starts', '0'], ['Deterministic starts', '6'], ['Deterministic starts', '2.5'],
      ['Store assessment as', '   '], ['Store assessment as', '../candidate'], ['Store assessment as', 'x'.repeat(65)]] },
  ])('refuses invalid protocol fields $field', async ({ invalid }) => {
    renderWorkbench();
    await selectInputs();
    const assess = assessButton();
    for (const [label, value] of invalid) {
      setProtocol();
      expect(assess).toBeEnabled();
      change(label, value);
      expect(assess).toBeDisabled();
      fireEvent.click(assess);
    }
    await noSubmission();
  });

  it('requires multiple starts for a measured searched centroid but permits one for a fitted fixed template', async () => {
    renderWorkbench();
    await selectInputs();
    change('Deterministic starts', '1');
    expect(assessButton()).toBeDisabled();
    await choose('Continuum plus Lorentzian fit', 'fixed_template');
    expect(assessButton()).toBeEnabled();
    await noSubmission();
  });

  it('rejects an otherwise adequate posterior belonging to a different real fit', async () => {
    renderWorkbench();
    await choose('Null continuum fit', 'peer_null_fit');
    await choose('Continuum plus Lorentzian fit', alternativeFit.name);
    await open('Null posterior');
    expect(await screen.findByRole('option', { name: `${posterior.name} — belongs to another null fit` })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    expect(assessButton()).toBeDisabled();
    await noSubmission();
  });

  it('rejects excessive work on the original measured band rather than silently shrinking the protocol', async () => {
    renderWorkbench();
    setProtocol('32', '20', '2');
    await selectInputs();
    setProtocol('2048', '3000', '5');
    expect((2048 + 1) * nullFit.n_bins * 3000 * 5 * 2).toBeGreaterThan(500000000);
    const assess = assessButton();
    expect(assess).toBeDisabled();
    fireEvent.click(assess);
    expect(screen.getByLabelText('Simulations')).toHaveValue('2048');
    expect(screen.getByLabelText('Maximum iterations')).toHaveValue('3000');
    expect(screen.getByLabelText('Deterministic starts')).toHaveValue('5');
    await noSubmission();
  });

  it('refuses authentic 8193-bin fit in the catalogue and in a restored draft even with inexpensive settings', async () => {
    const wide = catalog.fits.find(item => item.name === 'wide_null_fit');
    expect(wide?.n_bins).toBe(8193);
    expect(wide?.eligible).toBe(false);
    expect(wide?.reason).toMatch(/8192 fitted bins/);
    const first = renderWorkbench();
    setProtocol('32', '20', '2');
    await open('Null continuum fit');
    expect(await screen.findByRole('option', { name: `${wide!.name} — ${wide!.reason}` })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    const saved = workspaceSession();
    first.unmount();
    const key = `${PSD_ASSESSMENT_WORKSPACE_KEY}:draft`;
    const draft = { ...(saved.fields[key] as Record<string, unknown>), nullFit: restoredFitValue(wide!) };
    act(() => restoreWorkspaceSession({ ...saved, fields: { ...saved.fields, [key]: draft } }));
    renderWorkbench();
    await screen.findByText(/8,193 fitted bins/);
    expect(screen.getByText(/limited to 8,192 fitted bins/)).toBeVisible();
    expect(assessButton()).toBeDisabled();
    expect(screen.getByLabelText('Simulations')).toHaveValue('32');
    expect(screen.getByLabelText('Maximum iterations')).toHaveValue('20');
    expect(screen.getByLabelText('Deterministic starts')).toHaveValue('2');
    fireEvent.click(assessButton());
    await noSubmission();
  });

  it.each(['simulations-number', 'simulations-object', 'outputName', 'nullFit', 'alternativeFit', 'posterior'] as const)('preserves malformed restored %s draft until explicit repair', async scenario => {
    const repairs = {
      'simulations-number': ['simulations', 64, 'Simulations', '64'],
      'simulations-object': ['simulations', { value: 64 }, 'Simulations', '64'],
      outputName: ['outputName', { value: 'saved-assessment' }, 'Store assessment as', 'repaired-assessment'],
      nullFit: ['nullFit', { name: nullFit.name }, 'Null continuum fit', nullFit.name],
      alternativeFit: ['alternativeFit', [alternativeFit.name, alternativeFit.result_id], 'Continuum plus Lorentzian fit', alternativeFit.name],
      posterior: ['posterior', { name: posterior.name }, 'Null posterior', posterior.name],
    } as const;
    const [field, malformed, label, repaired] = repairs[scenario];
    const first = renderWorkbench();
    await selectInputs();
    const saved = workspaceSession();
    first.unmount();
    const key = `${PSD_ASSESSMENT_WORKSPACE_KEY}:draft`;
    const restored = { ...(saved.fields[key] as Record<string, unknown>), [field]: malformed };
    act(() => restoreWorkspaceSession({ ...saved, fields: { ...saved.fields, [key]: restored } }));
    expect(() => renderWorkbench()).not.toThrow();
    const assess = await screen.findByRole('button', { name: /^Assess QPO candidate$/ });
    expect(assess).toBeDisabled();
    expect(workspaceSession().fields[key]).toEqual(restored);
    await noSubmission();
    if (field === 'nullFit' || field === 'alternativeFit' || field === 'posterior') {
      await choose(label, repaired);
      if (field === 'nullFit') await choose('Null posterior', posterior.name);
    } else change(label, repaired);
    await waitFor(() => expect(assess).toBeEnabled());
    expect((workspaceSession().fields[key] as Record<string, unknown>)[field]).not.toEqual(malformed);
    await noSubmission();
  });
});
