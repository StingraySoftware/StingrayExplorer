import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { OBSERVATION_DRAFT_KEY, RECOVERY_DRAFT_KEY } from '@/api/simulatorDraft';
import { OBSERVATION_ANALYSIS_LABEL, RECOVERY_ANALYSIS_LABEL } from '@/api/simulatorSession';
import { restoreAnalyses, savedAnalyses } from '@/api/projectResults';
import { getWorkspaceChanges, markWorkspaceRestored } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { simulatorApi } from '@/api/simulatorApi';
import { jobApi } from '@/api/jobApi';
import { BackendStatusProvider } from '@/context/BackendContext';
import SimulatorWorkbench from '@/components/simulator/SimulatorWorkbench';
import { observationResponseMatches, recoveryResponseMatches } from '@/components/simulator/useSimulatorAuthority';
import { RECOVERY_PARAMETERS } from '@/components/simulator/validation';
import type { GenerateObservationRequest, InjectionRecoveryRequest, InjectionRecoveryView, SimulatedObservationView } from '@/types/simulator';
import capture from '@/test/rxteSimulator.json';
import { missionBackend } from './missionBackend';

type Operation = 'generation' | 'recovery';
type Result = SimulatedObservationView | InjectionRecoveryView;
const operations: Operation[] = ['generation', 'recovery'];
const parent = 'm82_sparse_parent';
const alternate = 'm82_sparse_alternate';
const recordedRecovery = 'm82_sparse_recorded';
const labels = {
  generation: { tab: 'Generate observation', submit: 'Generate observation', cancel: 'Cancel generation', output: 'Store observation as', seed: 'Observation seed', region: 'Simulated observation result', analysis: OBSERVATION_ANALYSIS_LABEL, draft: OBSERVATION_DRAFT_KEY, storedName: parent, hold: 'simulator-generation-result' as const },
  recovery: { tab: 'Injection recovery', submit: 'Run injection recovery', cancel: 'Cancel recovery', output: 'Store recovery as', seed: 'Recovery seed', region: 'Injection recovery result', analysis: RECOVERY_ANALYSIS_LABEL, draft: RECOVERY_DRAFT_KEY, storedName: recordedRecovery, hold: 'simulator-recovery-result' as const },
};
const backend = missionBackend({ simulatorWorkflows: true, simulatorRaces: true });
beforeAll(async () => { await backend.start(); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

const resultName = (operation: Operation, suffix: string) => (operation === 'generation' ? 'm82_race_' : 'm82_recovery_') + suffix;
const saved = (operation: Operation) => savedAnalyses()[labels[operation].analysis];
const button = (operation: Operation) => screen.getByRole('button', { name: new RegExp(`^${labels[operation].submit}$`) });
const region = (operation: Operation) => screen.getByRole('region', { name: labels[operation].region });
const pending = () => getWorkspaceChanges().pending;

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter initialEntries={['/simulator']}><Routes>
        <Route path="/simulator" element={<><Link to="/other">Leave simulator</Link><SimulatorWorkbench /></>} />
        <Route path="/other" element={<Link to="/simulator">Return to simulator</Link>} />
      </Routes></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}

function change(label: string, value: string | number) {
  fireEvent.change(screen.getByLabelText(label), { target: { value: String(value) } });
}
async function tab(operation: Operation) {
  await userEvent.click(screen.getByRole('tab', { name: labels[operation].tab }));
}
async function choose(name: string) {
  const select = await screen.findByRole('combobox', { name: 'Stored observation' });
  await waitFor(() => expect(select).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(select);
  await userEvent.click(await screen.findByRole('option', { name }));
}

async function configure(operation: Operation, output: string, source = parent) {
  await tab(operation);
  if (operation === 'generation') {
    const recipe = capture.generation.recipe;
    for (const [label, value] of Object.entries({
      'Store observation as': output, 'Duration (s)': recipe.duration, 'Time bin (s)': recipe.dt,
      'Mean rate (counts/s)': 1 / 64, 'Red-noise fractional rms': 0, 'Red-noise timescale (s)': recipe.red_timescale,
      'Oscillator fractional rms': 0, 'Oscillator centroid (Hz)': recipe.qpo_frequency,
      'Latent oscillator FWHM (Hz)': recipe.qpo_fwhm, 'PSD segment length (s)': recipe.segment_size,
      'Good-time intervals (s)': JSON.stringify(recipe.gti), 'Observation seed': 1606,
    })) change(label, value);
    const events = screen.getByRole('checkbox', { name: 'Generate event list' });
    if ((events as HTMLInputElement).checked) await userEvent.click(events);
  } else {
    await choose(source);
    const settings = capture.recovery;
    for (const [label, value] of Object.entries({
      'Store recovery as': output, 'Calibration trials': settings.calibration_trials,
      'Held-out null trials': settings.null_trials, 'Trials per injection level': settings.injection_trials,
      'Injection rms levels': '0.15', 'Tail probability alpha': settings.alpha,
      'Localization tolerance (Hz)': settings.localization_tolerance_hz, 'Recovery seed': settings.seed,
      'Minimum fit frequency (Hz)': settings.min_freq, 'Maximum fit frequency (Hz)': settings.max_freq,
      'Maximum iterations': settings.max_iterations, 'Deterministic starts': settings.starts,
    })) change(label, value);
    const accordion = screen.getByRole('button', { name: 'Fit and search controls' });
    if (accordion.getAttribute('aria-expanded') !== 'true') await userEvent.click(accordion);
    for (const parameter of RECOVERY_PARAMETERS) {
      const values = settings.parameters[parameter.name];
      change(parameter.label + ' starting value', values.value);
      change(parameter.label + ' lower bound', values.lower);
      change(parameter.label + ' upper bound', values.upper);
      const fixed = screen.getByRole('checkbox', { name: 'Fix ' + parameter.label });
      if ((fixed as HTMLInputElement).checked !== values.fixed) await userEvent.click(fixed);
    }
  }
  await waitFor(() => expect(button(operation)).toBeEnabled());
}

async function observation(name: string) {
  const source = (await simulatorApi.listObservations()).data?.find(item => item.name === name);
  if (!source?.result_id) throw new Error('Missing genuine stored simulator observation: ' + name);
  const result = await simulatorApi.getObservation(name, source.result_id);
  if (!result.success || !result.data) throw new Error(result.message);
  return { source, result: result.data };
}
async function recovery(name: string) {
  const source = (await simulatorApi.listRecoveries()).data?.find(item => item.name === name);
  if (!source?.result_id) throw new Error('Missing genuine stored recovery: ' + name);
  const result = await simulatorApi.getRecovery(name, source.result_id);
  if (!result.success || !result.data) throw new Error(result.message);
  return result.data;
}
async function actual(operation: Operation, name = labels[operation].storedName): Promise<Result> {
  return operation === 'generation' ? (await observation(name)).result : recovery(name);
}
function snapshot(result: Result, backendGeneration: number | null) {
  return { result, resultInputs: result.settings.requested,
    resultIdentity: { resultId: result.result_id, backendSessionId: result.backend_session_id, backendGeneration, completedAt: result.created_at },
    warnings: result.warnings, stale: true };
}

it('reopens genuine sparse numerical results without inventing spectra or unknown recovery estimates', async () => {
  const generated = (await observation(parent)).result;
  const recovered = await recovery(recordedRecovery);
  expect(generated.recipe.effective.mean_rate).toBe(1 / 64);
  expect(generated.diagnostics).toMatchObject({ expected_full_photons: .5, expected_observed_photons: .4375, realized_full_counts: 0, realized_observed_counts: 0 });
  expect(generated.counts.every(count => count === 0)).toBe(true);
  expect(generated.psd).toMatchObject({ status: 'unavailable', data: null });
  expect(recovered.threshold).toMatchObject({ status: 'unavailable', value: null, successful_trials: 0, failed_trials: 32 });
  expect(recovered.display.original_trials).toBe(96);
  expect(recovered.display.original_frequency_bins).toBe(45);
  expect(recovered.display).not.toHaveProperty('original_psd_bins');
  expect(recovered.display).not.toHaveProperty('psd_frequency_indices');
  for (const metric of [recovered.metrics.heldout_null, ...recovered.metrics.injected.flatMap(row => [row, row.localized_recovery])]) {
    expect(metric).toMatchObject({ total_trials: 32, valid_trials: 0, unknown_trials: 32, estimate: null, interval: [0, 1] });
  }
  const generation = (await backend.source.getBackendStatus()).generation;
  restoreAnalyses({ [labels.generation.analysis]: snapshot(generated, generation), [labels.recovery.analysis]: snapshot(recovered, generation) });
  restoreWorkspaceSession({ version: 1, fields: { 'Simulator:activeTab': 0 }, path: '/simulator' });
  markWorkspaceRestored();
  const submissions = await backend.simulatorSubmissions();
  mount();
  expect(await screen.findByText('Result ID: ' + generated.result_id)).toBeVisible();
  expect(screen.getByRole('img', { name: 'Simulated light curve' })).toBeVisible();
  expect(screen.queryByRole('img', { name: 'Generated power spectrum' })).toBeNull();
  expect(within(region('generation')).getByText(/No replacement spectrum is inferred/)).toBeVisible();
  expect(getWorkspaceChanges().dirty).toBe(false);
  await tab('recovery');
  expect(await screen.findByText('Result ID: ' + recovered.result_id)).toBeVisible();
  expect(within(region('recovery')).getByText('Qualified recovery experiment')).toBeVisible();
  expect(within(region('recovery')).getByText(/calibration threshold is unavailable/)).toHaveTextContent('Recovery decisions are unknown');
  expect(screen.getByRole('table', { name: 'Recovery calibration threshold' })).toHaveTextContent('0 / 32');
  expect(screen.getByRole('table', { name: 'Recovery outcome summaries' })).toHaveTextContent('Held-out null false positives');
  expect(screen.getByRole('table', { name: 'Recovery outcome summaries' })).toHaveTextContent('Withheld: unknown outcomes');
  expect(screen.getByRole('table', { name: 'Localized recovery summaries' })).toHaveTextContent('0 / 32');
  expect(screen.getByRole('img', { name: 'Recovery likelihood statistics' })).toBeVisible();
  expect(screen.getByRole('img', { name: 'Recovery fractions' })).toBeVisible();
  expect(screen.getByText('Display projection:', { exact: false })).toHaveTextContent(`${recovered.trials.index.length} of 96 trials`);
  expect(screen.getByText('Display projection:', { exact: false })).toHaveTextContent(`${recovered.axes.time.length} of 512 time bins`);
  expect(screen.getByText('Display projection:', { exact: false })).toHaveTextContent(`${recovered.axes.freq.length} of 45 frequency bins`);
  expect(screen.getByText(/source example is not reused/)).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: `Recorded failed-trial preview (${recovered.failures.length} displayed)` }));
  expect(await screen.findByRole('table', { name: 'Recovery failed trials' })).toHaveTextContent('contain zero total counts');
  expect(getWorkspaceChanges().dirty).toBe(false);
  await tab('generation');
  expect(screen.getByText('Result ID: ' + generated.result_id)).toBeVisible();
  expect(getWorkspaceChanges().dirty).toBe(false);
  change('Observation seed', 101);
  expect(getWorkspaceChanges().dirty).toBe(true);
  expect(saved('generation').resultIdentity?.resultId).toBe(generated.result_id);
  expect(saved('recovery').resultIdentity?.resultId).toBe(recovered.result_id);
  expect(await backend.simulatorSubmissions()).toEqual(submissions);
});

it.each(operations)('qualifies historical %s projections of genuine results', async operation => {
  const result = await actual(operation);
  // Historical save projections may lack full-product authority. Alter only
  // the saved capability flags; every numerical array is the real product.
  result.display.full_record_verified = false;
  result.display.export_full_product_available = false;
  restoreAnalyses({ [labels[operation].analysis]: snapshot(result, (await backend.source.getBackendStatus()).generation) });
  const count = await backend.simulatorSubmissions();
  mount(); await tab(operation);
  expect(within(region(operation)).getAllByText(/Historical.*preview/i).length).toBeGreaterThan(0);
  expect(within(region(operation)).getByText(/Only a display snapshot/)).toBeVisible();
  if (operation === 'recovery') {
    expect(within(region(operation)).getByText('Qualified recovery experiment')).toBeVisible();
    expect(within(region(operation)).queryByText('Complete recovery experiment')).toBeNull();
    expect(screen.getByRole('table', { name: 'Recovery outcome summaries' })).toHaveTextContent('Unverified historical estimate');
  }
  expect(await backend.simulatorSubmissions()).toEqual(count);
});

it('requires the submitted recipe, seed, output and immutable parent identities using genuine stored products', async () => {
  const a = await observation(parent); const b = await observation(alternate);
  const result = await recovery(recordedRecovery);
  const observationInput = a.result.settings.requested as unknown as Omit<GenerateObservationRequest, 'background'>;
  const recoveryInput = result.settings.requested as unknown as Omit<InjectionRecoveryRequest, 'background'>;
  expect(observationResponseMatches(a.result, observationInput)).toBe(true);
  expect(observationResponseMatches(b.result, observationInput)).toBe(false);
  expect(observationResponseMatches(a.result, { ...observationInput, output_name: b.result.name })).toBe(false);
  expect(observationResponseMatches(a.result, { ...observationInput, seed: Number(b.result.settings.requested.seed) })).toBe(false);
  expect(recoveryResponseMatches(result, recoveryInput, a.source)).toBe(true);
  expect(recoveryResponseMatches(result, recoveryInput, b.source)).toBe(false);
  for (const field of ['result_id', 'name'] as const) {
    // Deliberately pass a mismatched identity from another actual product,
    // without modifying the worker's scientific response.
    expect(recoveryResponseMatches(result, recoveryInput, { ...a.source, [field]: b.source[field] })).toBe(false);
  }
});

it('renders bounded actual recovery axes and complete counts using the recovery projection fields', async () => {
  const generated = await simulatorApi.startGeneration({
    output_name: 'm82_sparse_projection', seed: 1606,
    recipe: { ...capture.generation.recipe, duration: 1.125, dt: 1 / 2048,
      mean_rate: 1 / 64, red_rms: 0, qpo_rms: 0, qpo_frequency: 4, qpo_fwhm: 2,
      segment_size: .5625, gti: null, generate_events: false },
  });
  expect(generated.success).toBe(true);
  await waitFor(async () => { expect((await jobApi.getJob(generated.data!.job_id)).data?.status).toBe('completed'); }, { timeout: 60_000, interval: 500 });
  const { result: source } = await observation('m82_sparse_projection');
  const submitted = await simulatorApi.startRecovery({
    ...capture.recovery, output_name: 'm82_recovery_projection', observation_name: source.name,
    expected_observation_id: source.result_id!, null_trials: 248, injection_trials: 248,
    injection_rms: [.15], min_freq: 1, max_freq: 1020, starts: 1,
    parameters: { ...capture.recovery.parameters,
      lorentzian_frequency: { value: 4, lower: 4, upper: 4, fixed: true },
      lorentzian_fwhm: { value: 2, lower: 2, upper: 8, fixed: false },
    },
  });
  expect(submitted.success).toBe(true);
  await waitFor(async () => { expect((await jobApi.getJob(submitted.data!.job_id)).data?.status).toBe('completed'); }, { timeout: 120_000, interval: 500 });
  const recorded = await recovery('m82_recovery_projection');
  expect(recorded.display).toMatchObject({ original_trials: 528, original_bins: 2304, original_frequency_bins: 573 });
  expect(recorded.display.frequency_indices[0]).toBe(0);
  expect(recorded.display.frequency_indices.at(-1)).toBe(572);
  expect(recorded.display).not.toHaveProperty('original_psd_bins');
  expect(recorded.display).not.toHaveProperty('psd_frequency_indices');
  expect(recorded.axes.freq).toHaveLength(512);
  expect(recorded.trials.index).toHaveLength(512);
  expect(recorded.axes.time).toHaveLength(1024);
  expect(recorded.axes.time).toEqual(recorded.display.time_indices.map(index => (index + .5) / 2048));
  recorded.axes.freq.forEach((value, index) => {
    expect(value).toBeCloseTo((recorded.display.frequency_indices[index] + 1) / .5625, 10);
  });
  expect(recorded.trials.index).toEqual(recorded.display.trial_indices);
  restoreAnalyses({ [labels.recovery.analysis]: snapshot(recorded, (await backend.source.getBackendStatus()).generation) });
  mount(); await tab('recovery');
  const projection = await screen.findByText(/Display projection:/);
  expect(projection).toHaveTextContent('512 of 528 trials');
  expect(projection).toHaveTextContent('1,024 of 2,304 time bins');
  expect(projection).toHaveTextContent('512 of 573 frequency bins');
}, 200_000);

it.each(operations)('rejects stale enabled %s DOM handlers before a new epoch, edited draft, or restored project commits', async operation => {
  mount(); await configure(operation, resultName(operation, 'away'));
  const count = await backend.simulatorSubmissions();
  const generation = (await backend.source.getBackendStatus()).generation;
  const changedResult = await actual(operation);
  let old = button(operation);
  act(() => { publishBackendEpoch(generation, false); publishBackendEpoch(generation, true); fireEvent.click(old); });
  await waitFor(() => expect(button(operation)).toBeEnabled());
  const field = operation === 'generation' ? 'duration' : 'calibrationTrials';
  const fieldLabel = operation === 'generation' ? 'Duration (s)' : 'Calibration trials';
  const previous = workspaceSession().fields[labels[operation].draft] as Record<string, unknown>;
  old = button(operation);
  act(() => {
    setWorkspaceFields({ [labels[operation].draft]: { ...previous, [field]: operation === 'generation' ? '0' : '31' } });
    expect(screen.getByLabelText(fieldLabel)).toHaveValue('32');
    expect(old).toBeEnabled(); fireEvent.click(old);
  });
  expect(button(operation)).toBeDisabled();
  change(fieldLabel, 32);
  await waitFor(() => expect(button(operation)).toBeEnabled());
  old = button(operation);
  act(() => {
    restoreAnalyses({ [labels[operation].analysis]: snapshot(changedResult, generation) });
    expect(screen.queryByText('Result ID: ' + changedResult.result_id)).toBeNull();
    expect(old).toBeEnabled(); fireEvent.click(old);
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(await backend.simulatorSubmissions()).toEqual(count);
  expect(saved(operation).resultIdentity?.resultId).toBe(changedResult.result_id);
  expect(pending()).toBe(false);
});

it.each(operations)('finishes %s off-route while preserving a different unsent draft', async operation => {
  const name = resultName(operation, 'away');
  const count = await backend.simulatorSubmissions();
  mount(); await configure(operation, name);
  const held = await backend.holdNext(labels[operation].hold);
  try {
    await userEvent.click(button(operation)); await held.wait();
    change(labels[operation].output, 'unsent-next-calculation'); change(labels[operation].seed, 101);
    await userEvent.click(screen.getByRole('link', { name: 'Leave simulator' }));
    expect(pending()).toBe(true);
  } finally { held.release(); }
  await waitFor(() => expect(pending()).toBe(false));
  const recorded = await actual(operation, name);
  expect(saved(operation).resultIdentity?.resultId).toBe(recorded.result_id);
  expect(saved(operation).resultInputs?.seed).toBe(recorded.settings.requested.seed);
  await userEvent.click(screen.getByRole('link', { name: 'Return to simulator' }));
  expect(await screen.findByText('Result ID: ' + recorded.result_id)).toBeVisible();
  expect(screen.getByLabelText(labels[operation].output)).toHaveValue('unsent-next-calculation');
  expect(screen.getByLabelText(labels[operation].seed)).toHaveValue('101');
  expect(await backend.simulatorSubmissions()).toEqual({ ...count, [operation]: count[operation] + 1 });
}, 90_000);

it.each(operations)('keeps restored %s results and inputs through no-overwrite failure and a real queued worker cancellation', async operation => {
  const recorded = await actual(operation);
  const generation = (await backend.source.getBackendStatus()).generation;
  restoreAnalyses({ [labels[operation].analysis]: snapshot(recorded, generation) });
  mount(); await configure(operation, labels[operation].storedName);
  const previous = saved(operation).resultInputs;
  expect(saved(operation).resultIdentity?.resultId).toBe(recorded.result_id);
  await userEvent.click(button(operation));
  expect(await screen.findByText(/scientific product already uses/)).toBeVisible();
  await waitFor(() => expect(pending()).toBe(false));
  expect(within(region(operation)).getByText('Result ID: ' + recorded.result_id)).toBeVisible();
  expect(saved(operation).resultInputs).toEqual(previous);
  expect(await actual(operation)).toEqual(recorded);
  const before = (await jobApi.listJobs()).data ?? [];
  const release = await backend.reserveWorkerMemory();
  try {
    change(labels[operation].output, resultName(operation, 'cancel'));
    await userEvent.click(button(operation));
    const cancel = await screen.findByRole('button', { name: labels[operation].cancel });
    await userEvent.click(cancel);
    expect(await screen.findByText('The background analysis was cancelled')).toBeVisible();
    const candidates = ((await jobApi.listJobs()).data ?? []).filter(job => !before.some(old => old.id === job.id));
    expect(candidates).toHaveLength(1);
    expect(candidates[0].status).toBe('cancelled');
  } finally { release(); }
  expect(saved(operation).resultIdentity?.resultId).toBe(recorded.result_id);
  expect(saved(operation).resultInputs).toEqual(previous);
}, 90_000);

it.each(operations)('fences old %s completion when a read-only result is restored while waiting', async operation => {
  const recorded = await actual(operation);
  const generation = (await backend.source.getBackendStatus()).generation;
  mount(); await configure(operation, resultName(operation, 'restored'));
  const held = await backend.holdNext(labels[operation].hold);
  try {
    await userEvent.click(button(operation)); await held.wait();
    act(() => restoreAnalyses({ [labels[operation].analysis]: snapshot(recorded, generation) }));
    expect(await screen.findByText('Result ID: ' + recorded.result_id)).toBeVisible();
  } finally { held.release(); }
  await waitFor(() => expect(pending()).toBe(false));
  expect(within(region(operation)).getByText(/Read-only/)).toBeVisible();
  expect(saved(operation).resultIdentity?.resultId).toBe(recorded.result_id);
  expect((await actual(operation, resultName(operation, 'restored'))).result_id).not.toBe(recorded.result_id);
}, 90_000);

it.each(operations)('invalidates delayed real %s job completion across a same-generation readiness transition', async operation => {
  const generation = (await backend.source.getBackendStatus()).generation;
  mount(); await configure(operation, resultName(operation, 'tab'));
  const held = await backend.holdNext(labels[operation].hold);
  try {
    await userEvent.click(button(operation)); await held.wait();
    expect(pending()).toBe(true);
    act(() => { publishBackendEpoch(generation, false); publishBackendEpoch(generation, true); });
  } finally { held.release(); }
  await waitFor(() => expect(pending()).toBe(false));
  expect((await actual(operation, resultName(operation, 'tab'))).result_id).toBeTruthy();
  expect(saved(operation)).toBeUndefined();
}, 90_000);

it('keeps both real worker owners independent while the generation response is delayed on the other tab', async () => {
  mount(); await configure('generation', resultName('generation', 'concurrent'));
  const held = await backend.holdNext(labels.generation.hold);
  let recovered: InjectionRecoveryView;
  try {
    await userEvent.click(button('generation')); await held.wait();
    await configure('recovery', resultName('recovery', 'concurrent'), alternate);
    await userEvent.click(button('recovery'));
    await screen.findByText('Recorded recovery: ' + resultName('recovery', 'concurrent'), {}, { timeout: 60_000 });
    recovered = await recovery(resultName('recovery', 'concurrent'));
    expect(saved('recovery').resultIdentity?.resultId).toBe(recovered.result_id);
    expect(saved('generation')).toBeUndefined();
    expect(pending()).toBe(true);
  } finally { held.release(); }
  await waitFor(() => expect(pending()).toBe(false));
  expect(screen.getByRole('combobox', { name: 'Stored observation' })).toHaveTextContent(alternate);
  expect(saved('recovery').resultIdentity?.resultId).toBe(recovered!.result_id);
  await tab('generation');
  const observed = (await observation(resultName('generation', 'concurrent'))).result;
  expect(await screen.findByText('Result ID: ' + observed.result_id)).toBeVisible();
}, 90_000);

it('fences real recovery completion after selecting another observation and returning to the same parent', async () => {
  mount(); await configure('recovery', resultName('recovery', 'source'));
  const held = await backend.holdNext(labels.recovery.hold);
  try {
    await userEvent.click(button('recovery')); await held.wait();
    await choose(alternate); await choose(parent);
  } finally { held.release(); }
  await waitFor(() => expect(pending()).toBe(false));
  expect(saved('recovery')).toBeUndefined();
  expect((await recovery(resultName('recovery', 'source'))).parent_observation.name).toBe(parent);
}, 90_000);

it('invalidates pending recovery when the catalogue refresh discovers a real same-name replacement', async () => {
  const original = await observation(parent);
  mount(); await configure('recovery', resultName('recovery', 'replace'));
  const held = await backend.holdNext(labels.recovery.hold);
  try {
    await userEvent.click(button('recovery')); await held.wait();
    await backend.replaceSimulatorParent();
    const replaced = await observation(parent);
    expect(replaced.result.result_id).not.toBe(original.result.result_id);
    expect(replaced.result.backend_session_id).toBe(original.result.backend_session_id);
    await userEvent.click(screen.getByRole('button', { name: 'Refresh observations' }));
    expect(await screen.findByText('Saved observation unavailable in the current backend')).toBeVisible();
  } finally { held.release(); }
  await waitFor(() => expect(pending()).toBe(false));
  expect(saved('recovery')).toBeUndefined();
  expect((await recovery(resultName('recovery', 'replace'))).parent_observation.result_id).toBe(original.result.result_id);
}, 90_000);

it.each(operations)('discards an old real %s job completion across backend restart on the same loopback port', async operation => {
  const before = await backend.source.getBackendStatus();
  const prior = await observation(parent);
  const earlierRecovery = await recovery(recordedRecovery);
  mount(); await configure(operation, resultName(operation, 'restart'));
  const held = await backend.holdNext(labels[operation].hold);
  try {
    await userEvent.click(button(operation)); await held.wait();
    expect(pending()).toBe(true);
    await act(async () => { await backend.restart(); });
  } finally { held.release(); }
  await waitFor(() => expect(pending()).toBe(false));
  expect(saved(operation)).toBeUndefined();
  const after = await backend.source.getBackendStatus();
  expect(after.port).toBe(before.port);
  expect(after.generation).toBeGreaterThan(before.generation!);
  const current = await observation(parent);
  expect(current.result.result_id).not.toBe(prior.result.result_id);
  expect(current.result.backend_session_id).not.toBe(prior.result.backend_session_id);
  const submitted = earlierRecovery.settings.requested as unknown as Omit<InjectionRecoveryRequest, 'background'>;
  expect(recoveryResponseMatches(earlierRecovery, submitted, { ...prior.source, backend_session_id: current.source.backend_session_id })).toBe(false);
}, 90_000);
