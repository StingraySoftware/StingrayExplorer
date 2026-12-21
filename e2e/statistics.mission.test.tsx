import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { statisticsApi } from '@/api/statisticsApi';
import { savedAnalyses } from '@/api/projectResults';
import StatisticalFunctionsPage from '@/pages/Utilities/StatisticalFunctions';
import capture from '@/test/missionStatisticsWorkbench.json';
import { measuredStatisticsBackend } from './measuredStatisticsBackend';

const backend = measuredStatisticsBackend('statistics');
const cases = capture.cases;
const clients: QueryClient[] = [];
beforeAll(async () => { await backend.start(); });
afterEach(async () => { await backend.command('release'); cleanup(); for (const client of clients.splice(0)) client.clear(); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}><BackendStatusProvider source={backend.source}>
    <MemoryRouter><StatisticalFunctionsPage /></MemoryRouter>
  </BackendStatusProvider></QueryClientProvider>);
}
const panel = () => screen.getByRole('tabpanel');
const field = (label: string, value: string | number, index?: number) => fireEvent.change(
  index === undefined ? within(panel()).getByLabelText(label) : within(panel()).getAllByLabelText(label)[index],
  { target: { value: String(value) } },
);
const button = (label: string) => within(panel()).getByRole('button', { name: label });
async function tab(name: string) { await userEvent.click(screen.getByRole('tab', { name })); }
async function select(label: string, option: string) {
  await userEvent.click(within(panel()).getByLabelText(label));
  await userEvent.click(await screen.findByRole('option', { name: option }));
}
function float64Bits(value: number): bigint {
  const view = new DataView(new ArrayBuffer(8));
  view.setFloat64(0, value);
  return view.getBigUint64(0);
}
// Only these measured results differed in native Windows ARM64/x64 replay.
// Direct Stingray and independent null distributions verified the values;
// each bound is the observed binary64 ULP difference from the capture.
const measuredUlps: Partial<Record<keyof typeof cases, Readonly<Record<string, bigint>>>> = {
  pds_detect_default: { detection_level: 1n },
  z_eval: { probability: 3n, log_probability: 5n },
  fold_detect_default: { detection_level: 2n },
  pdm_eval: { probability: 6n, log_probability: 17n },
  pdm_default: { probability: 8n, log_probability: 4n },
  confidence: { lower: 1n, upper: 1n },
};
function expectHistoricalResult(key: keyof typeof cases, actual: unknown) {
  const expected = cases[key].data as Readonly<Record<string, unknown>>;
  const limits = measuredUlps[key];
  if (!limits) {
    expect(actual).toMatchObject(expected);
    return;
  }
  const exact = Object.fromEntries(Object.entries(expected).filter(([field]) => !(field in limits)));
  expect(actual).toMatchObject(exact);
  const values = actual as Record<string, unknown>;
  for (const [field, limit] of Object.entries(limits)) {
    const value = values[field];
    const historical = expected[field];
    if (typeof value !== 'number' || typeof historical !== 'number') {
      throw new TypeError(`${key}.${field}: expected a numerical result`);
    }
    expect(Number.isFinite(value) && Math.sign(value) === Math.sign(historical), field).toBe(true);
    const distance = float64Bits(value) - float64Bits(historical);
    expect(distance >= -limit && distance <= limit,
      `${key}.${field}: ${value} is ${distance} binary64 ULPs from ${historical}`).toBe(true);
  }
}
async function result(label: string, key: keyof typeof cases) {
  await waitFor(() => expectHistoricalResult(key, savedAnalyses()[label]?.result));
}
function show(value: string | number) { expect(within(panel()).getAllByText(String(value), { exact: true }).length).toBeGreaterThan(0); }
async function submit(label: string, analysis: string, key: keyof typeof cases) {
  await waitFor(() => expect(button(label)).toBeEnabled());
  await userEvent.click(button(label));
  await result(analysis, key);
}

it('binds every typed operation and API default through the constrained real routes', async () => {
  // The backend accepts only captured exact routes/payloads, including explicit
  // API defaults. Every result is computed by the production typed route.
  const p = cases.pds_default.request, z = cases.z_default.request;
  const f = cases.fold_default.request, pdm = cases.pdm_default.request;
  const calls = [
    ['gaussian_two', statisticsApi.gaussian({ ...cases.gaussian_two.request, sidedness: 'two-sided' })],
    ['trials_forward', statisticsApi.trials({ ...cases.trials_forward.request, direction: 'single-to-multi' })],
    ['pds_default', statisticsApi.evaluatePds({ power: p.power })],
    ['pds_detect_default', statisticsApi.detectPds({ false_alarm_probability: cases.pds_detect_default.request.false_alarm_probability })],
    ['z_default', statisticsApi.evaluateZ2({ z2: z.z2 })],
    ['z_detect_default', statisticsApi.detectZ2({ false_alarm_probability: cases.z_detect_default.request.false_alarm_probability })],
    ['fold_default', statisticsApi.evaluateFold({ statistic: f.statistic, n_phase_bins: f.n_phase_bins })],
    ['fold_detect_default', statisticsApi.detectFold({ false_alarm_probability: cases.fold_detect_default.request.false_alarm_probability, n_phase_bins: f.n_phase_bins })],
    ['pdm_default', statisticsApi.evaluatePdm({ statistic: pdm.statistic, n_samples: pdm.n_samples, n_phase_bins: pdm.n_phase_bins })],
    ['pdm_detect_default', statisticsApi.detectPdm({ false_alarm_probability: cases.pdm_detect_default.request.false_alarm_probability, n_samples: pdm.n_samples, n_phase_bins: pdm.n_phase_bins })],
    ['confidence', statisticsApi.confidenceLimits(cases.confidence.request)],
    ['upper', statisticsApi.upperLimits(cases.upper.request)],
    ['conversion', statisticsApi.convertModulation({ ...cases.conversion.request, quantity: 'pulsed_fraction' })],
  ] as const;
  for (const [key, pending] of calls) {
    const response = await pending;
    expect(response.success, `${key}: ${response.message}`).toBe(true);
    expectHistoricalResult(key, response.data);
  }
});

it('converts real measured probability and extreme logarithmic tail, fencing duplicate submission', async () => {
  mount();
  field('Tail probability p', cases.gaussian_two.request.probability);
  await select('Tail convention', 'Two-sided total probability');
  const before = await backend.command('count', /^submissions \d+$/);
  await backend.command('hold-gaussian', 'armed');
  const held = backend.waitForLine('response held');
  await userEvent.click(button('Convert to Gaussian sigma'));
  await held;
  expect(button('Calculating…')).toBeDisabled();
  const count = await backend.command('count', /^submissions \d+$/);
  expect(Number(count?.split(' ')[1])).toBe(Number(before?.split(' ')[1])+1);
  await act(async () => { await backend.command('release'); });
  await result('Gaussian Significance', 'gaussian_two');
  show(cases.gaussian_two.data.sigma);
  show(cases.gaussian_two.data.effective_one_sided_probability);
  await select('Probability input mode', 'Natural log ln(p)');
  await select('Tail convention', 'One-sided upper tail');
  field('Natural log probability ln(p)', cases.gaussian_log.request.log_probability);
  await submit('Convert to Gaussian sigma', 'Gaussian Significance', 'gaussian_log');
  show(cases.gaussian_log.data.sigma);
  expect(within(panel()).getAllByText(String(cases.gaussian_log.data.effective_one_sided_log_probability), { exact: true })).toHaveLength(2);
  expect(within(panel()).getByText(/linear probability underflowed/i)).toBeVisible();
});

it('applies both actual independent-trial corrections and preserves the boundary rules', async () => {
  mount();
  await userEvent.click(button('Trial correction'));
  const original = cases.trials_forward.request;
  field('Single-trial probability', original.probability);
  field('Independent trials', original.n_trials);
  await submit('Correct probability', 'Independent Trial Correction', 'trials_forward');
  await select('Correction direction', 'Overall multi-trial → single trial');
  field('Overall multi-trial probability', cases.trials_reverse.request.probability);
  await submit('Correct probability', 'Independent Trial Correction', 'trials_reverse');
  show(cases.trials_reverse.data.output_probability);
  field('Overall multi-trial probability', '1');
  expect(within(panel()).getByText(/must be less than 1/i)).toBeVisible();
  expect(button('Correct probability')).toBeDisabled();
  await select('Correction direction', 'Single trial → overall multi-trial');
  field('Single-trial probability', '0');
  await submit('Correct probability', 'Independent Trial Correction', 'trials_boundary');
});

it('keeps the previous measured PDS result through real overflow refusal and independent detection threshold', async () => {
  mount();
  await tab('Power spectrum');
  const req = cases.pds_eval.request;
  field('Observed Leahy power', req.power);
  field('Independent trials', req.n_trials);
  field('Averaged spectra', req.n_summed_spectra);
  field('Rebin factor', req.n_rebin);
  const evaluation = 'Power-spectrum significance Evaluation';
  await submit('Evaluate false-alarm probability', evaluation, 'pds_eval');
  show(cases.pds_eval.data.log_probability);
  expect(within(panel()).getByText(/linear probability underflowed/i)).toBeVisible();
  const previous = structuredClone(savedAnalyses()[evaluation]);
  field('Observed Leahy power', '1e308');
  await userEvent.click(button('Evaluate false-alarm probability'));
  expect(await within(panel()).findByText(/power x n_summed_spectra x n_rebin must remain finite/)).toBeVisible();
  expect(within(panel()).getByText(/previous successful result remains/i)).toBeVisible();
  expect(savedAnalyses()[evaluation].result).toEqual(previous.result);
  show(cases.pds_eval.data.log_probability);
  await userEvent.click(button('Find detection level'));
  field('Overall false-alarm probability', cases.pds_detect.request.false_alarm_probability);
  await submit('Calculate detection level', 'Power-spectrum significance Detection Level', 'pds_detect');
  show(cases.pds_detect.data.detection_level);
  show('observed_statistic >= detection_level');
  await userEvent.click(button('Evaluate observation'));
  show(cases.pds_eval.data.log_probability);
});

it('evaluates and inverts measured Z², folded and phase-dispersion statistics with the declared null tails', async () => {
  mount();
  for (const config of [
    { tab: 'Z-squared', title: 'Z²ₙ significance', eval: 'z_eval', detect: 'z_detect', fields: {
      'Observed Z-squared statistic': cases.z_eval.request.z2,
      'Harmonics': cases.z_eval.request.harmonics,
      'Independent trials': cases.z_eval.request.n_trials,
      'Averaged periodograms': cases.z_eval.request.n_summed_spectra,
    } },
    { tab: 'Epoch folding', title: 'Epoch-folding significance', eval: 'fold_eval', detect: 'fold_detect', fields: {
      'Observed epoch-folding statistic': cases.fold_eval.request.statistic,
      'Independent trials': cases.fold_eval.request.n_trials,
      'Phase bins': cases.fold_eval.request.n_phase_bins,
    } },
    { tab: 'Phase dispersion', title: 'Phase-dispersion significance', eval: 'pdm_eval', detect: 'pdm_detect', fields: {
      'Observed inverse PDM peak statistic': cases.pdm_eval.request.statistic,
      'Independent trials': cases.pdm_eval.request.n_trials,
      'Phase bins': cases.pdm_eval.request.n_phase_bins,
      'Time-series samples': cases.pdm_eval.request.n_samples,
    } },
  ] as const) {
    await tab(config.tab);
    for (const [label, value] of Object.entries(config.fields)) field(label, value);
    const evaluation = `${config.title} Evaluation`;
    await submit('Evaluate false-alarm probability', evaluation, config.eval);
    const actual = savedAnalyses()[evaluation].result as { log_probability: number };
    show(actual.log_probability);
    await userEvent.click(button('Find detection level'));
    field('Overall false-alarm probability', cases[config.detect].request.false_alarm_probability);
    await submit('Calculate detection level', `${config.title} Detection Level`, config.detect);
    show(cases[config.detect].data.detection_level);
    show(cases[config.detect].data.decision_rule);
    if (config.detect === 'pdm_detect') expect(within(panel()).getAllByText('lower tail').length).toBeGreaterThan(0);
  }
});

it('calculates real measured confidence and corrected upper limits, with missing counts and modulation conversion', async () => {
  mount(); await tab('Confidence & limits');
  const conf = cases.confidence.request;
  field('Signal power', conf.power);
  field('Number of powers (n)', conf.n, 0);
  field('Confidence', conf.confidence, 0);
  await select('The n powers are', 'Averaged (an averaged spectrum)');
  await submit('Calculate limits', 'Power Confidence Limits', 'confidence');
  const actual = savedAnalyses()['Power Confidence Limits'].result as typeof cases.confidence.data;
  show(actual.lower); show(actual.upper);
  await userEvent.click(button('Upper limits'));
  const upper = cases.upper.request;
  field('Measured power', upper.power);
  field('Confidence', upper.confidence, 1);
  field('Counts (optional)', upper.counts);
  await userEvent.click(within(panel()).getByLabelText('FFT bin response correction'));
  field('Frequency / Nyquist', upper.nyq_ratio);
  await submit('Calculate upper limits', 'Signal Upper Limits', 'upper');
  show(cases.upper.data.power_upper_limit); show(cases.upper.data.amplitude_upper_limit); show(cases.upper.data.pulsed_fraction_upper_limit);
  field('Counts (optional)', '');
  field('Confidence', cases.upper_no_counts.request.confidence, 1);
  await userEvent.click(within(panel()).getByLabelText('FFT bin response correction'));
  field('Frequency / Nyquist', 0);
  await submit('Calculate upper limits', 'Signal Upper Limits', 'upper_no_counts');
  expect(within(panel()).getAllByText('needs counts')).toHaveLength(2);
  await userEvent.click(button('Convert modulation'));
  await select('Convert from', 'Pulsed fraction');
  field('Value', cases.conversion.request.value);
  field('Counts (needed for signal power)', cases.conversion.request.counts);
  await submit('Convert', 'Modulation Conversion', 'conversion');
  show(cases.conversion.data.signal_power);
});
