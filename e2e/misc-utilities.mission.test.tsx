import { afterAll, beforeAll, beforeEach, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { dataApi } from '@/api/dataApi';
import { miscApi } from '@/api/miscApi';
import { savedAnalyses } from '@/api/projectResults';
import MiscPage from '@/pages/Utilities/Misc';
import { modelingBackend } from './modelingBackend';

const backend = modelingBackend('tests.serve_utility_forms');
const prefix = '/api/utilities/misc/';
let measured: {
  x: number[]; counts: number[]; errors: number[]; grid_x: number[]; grid_counts: number[]; grid_errors: number[];
  matrix: number[][]; mean: number[]; sem: number[]; energies: number[]; energy_edges: number[];
  poisson: number[]; corrected: number[]; baseline: number[]; blackmann: number[];
};
beforeAll(async () => { await backend.start(); measured = JSON.parse(await backend.command('reference')); });
beforeEach(async () => { expect(await backend.command('seed')).toBe('seeded'); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><MiscPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}
const panel = () => within(screen.getByRole('tabpanel'));
const button = (name: string) => panel().getByRole('button', { name });
const edit = (name: string | RegExp, value: string | number) => fireEvent.change(panel().getByLabelText(name), { target: { value: String(value) } });
const tab = (name: string) => userEvent.click(screen.getByRole('tab', { name }));
async function select(label: string, option: string | RegExp) {
  await userEvent.click(await panel().findByLabelText(label));
  await userEvent.click(await screen.findByRole('option', { name: option }));
}
const values = (label: string, data: number[]) => edit(label, data.join(' '));
async function posts() {
  return (JSON.parse(await backend.command('submissions')) as { path: string; body: Record<string, unknown> | null }[])
    .filter(record => record.body !== null);
}
async function ready() { await screen.findByText(/Runtime caps:/); }
function compare(actual: number[], expected: number[]) {
  expect(actual).toHaveLength(expected.length);
  actual.forEach((value, i) => expect(value).toBeCloseTo(expected[i], 11));
}

type Graph = HTMLElement & { data?: { x?: number[]; y?: number[] }[] };
const graphs = () => Array.from(screen.getByRole('tabpanel').querySelectorAll<Graph>('.js-plotly-plot'));

it('holds actual installed capability response and disables rebin while loading', async () => {
  expect(await backend.command('hold ' + prefix + 'capabilities')).toBe('armed');
  const held = backend.nextControlLine();
  mount();
  try {
    expect(await held).toBe('held ' + prefix + 'capabilities 200');
    expect(screen.getByText(/Loading installed Stingray capabilities/)).toBeVisible();
    expect(button('Rebin data')).toBeDisabled();
  } finally { expect(await backend.command('release')).toBe('released'); }
  await ready();
  expect(panel().getByText(/Paste aligned x\/y arrays/)).toBeVisible();
});

it('posts actual measured linear rebin and independent error arrays, prevents duplicates and renders both exact tables', async () => {
  const capabilities = (await miscApi.capabilities()).data!;
  mount();
  await ready();
  values('x values', measured.x);
  values('y values', measured.counts);
  values('1σ uncertainties (optional)', measured.errors);
  edit('Original dx (optional)', 1);
  edit('New dx', 2);
  expect(await backend.command('hold ' + prefix + 'rebin/linear')).toBe('armed');
  const held = backend.nextControlLine();
  try {
    await userEvent.click(button('Rebin data'));
    expect(await held).toBe('held ' + prefix + 'rebin/linear 200');
    const runningButton = panel().getByRole('button', { name: /Rebin data|Running/ });
    expect(runningButton).toBeDisabled();
    runningButton.click();
  } finally { expect(await backend.command('release')).toBe('released'); }
  await panel().findByText('Rebinned exact values');
  const expected = measured.counts.filter((_, i) => i % 2 === 0).map((count, i) => count + measured.counts[2 * i + 1]);
  const result = savedAnalyses()['Linear rebinning'].result as { original: { x: number[]; y: number[] }; rebinned: { x: number[]; y: number[]; y_error: number[] }; warnings: string[] };
  expect(result.original.y).toEqual(measured.counts);
  compare(result.rebinned.y, expected);
  compare(result.rebinned.y_error, expected.map(Math.sqrt));
  expect(result.warnings.some(warning => warning.includes('PR #953'))).toBe(capabilities.rebin.linear_uncertainty_workaround_required);
  expect(panel().getByText('Original exact values')).toBeVisible();
  await waitFor(() => {
    const graph = graphs()[0];
    expect(graph?.data).toHaveLength(2);
    expect(graph?.data?.[0]).toMatchObject({ x: measured.x, y: measured.counts });
    expect(graph?.data?.[1]).toMatchObject({ x: result.rebinned.x, y: result.rebinned.y });
  }, { timeout: 15_000 });
  expect(await posts()).toEqual([{ path: prefix + 'rebin/linear', body: {
    x: measured.x, y: measured.counts, dx_new: 2, y_error: measured.errors, method: 'sum', dx: 1,
  } }]);
}, 40_000);

it('rejects fractional uncertainty and wider target before submission, then accepts measured quantized timestamps', async () => {
  mount();
  await ready();
  values('x values', measured.x);
  values('y values', measured.counts);
  values('1σ uncertainties (optional)', measured.errors);
  edit('Original dx (optional)', 1);
  edit('New dx', 2.5);
  expect(panel().getByText(/requires an integer new dx \/ original dx ratio/)).toBeVisible();
  expect(button('Rebin data')).toBeDisabled();
  values('x values', measured.x.slice(0, 2));
  values('y values', measured.counts.slice(0, 2));
  values('1σ uncertainties (optional)', measured.errors.slice(0, 2));
  edit('New dx', 3);
  expect(panel().getByText(/no complete output bin fits/)).toBeVisible();
  expect(button('Rebin data')).toBeDisabled();
  expect(await posts()).toEqual([]);
  const x = measured.grid_x.map(value => 1e12 + value);
  values('x values', x);
  values('y values', measured.grid_counts);
  values('1σ uncertainties (optional)', measured.grid_errors);
  edit('Original dx (optional)', 0.1);
  edit('New dx', 0.2);
  expect(button('Rebin data')).toBeEnabled();
  await userEvent.click(button('Rebin data'));
  await panel().findByText('Rebinned exact values');
  const result = savedAnalyses()['Linear rebinning'].result as { rebinned: { x: number[]; y: number[] }; warnings: string[] };
  const grouped = measured.grid_counts.filter((_, i) => i % 2 === 0).map((value, i) => value + measured.grid_counts[2*i+1]);
  compare(result.rebinned.y, grouped);
  expect(result.warnings.some(warning => warning.includes('floating-point ULPs'))).toBe(true);
  expect((await posts())[0].body).toMatchObject({ x, y: measured.grid_counts, y_error: measured.grid_errors, dx: 0.1, dx_new: 0.2 });
}, 45_000);

it('uses logarithmic mean-only rebinning for measured counts', async () => {
  mount(); await ready();
  await select('Rebin mode', 'Logarithmic');
  values('x values', measured.x);
  values('y values', measured.counts);
  edit('Fractional growth factor', 0.1);
  await userEvent.click(button('Rebin data'));
  await panel().findByText('Rebinned exact values');
  expect(savedAnalyses()['Logarithmic rebinning'].result).toMatchObject({ mode: 'logarithmic', method: 'mean' });
  expect(await posts()).toEqual([{ path: prefix + 'rebin/logarithmic', body: { x: measured.x, y: measured.counts, factor: 0.1, y_error: null, dx: null } }]);
  await waitFor(() => expect(graphs()[0]?.data?.length).toBeGreaterThan(0), { timeout: 15_000 });
});

it('renders fitted baseline of actual observed counts and retains it after real extreme-lambda refusal', async () => {
  mount(); await ready(); await tab('Baseline');
  values('x values', measured.x); values('y values', measured.counts);
  await userEvent.click(button('Estimate baseline'));
  await panel().findByText('Exact baseline result');
  const earlier = savedAnalyses()['Baseline estimation'].result as { baseline: number[]; corrected: number[] };
  compare(earlier.baseline, measured.baseline);
  compare(earlier.corrected, measured.corrected);
  edit('Lambda (smoothness)', '1e308');
  await userEvent.click(button('Estimate baseline'));
  await panel().findByText(/outside the finite float range/);
  expect(savedAnalyses()['Baseline estimation'].result).toEqual(earlier);
  expect(panel().getByText('Exact baseline result')).toBeVisible();
  await waitFor(() => expect(graphs()[0]?.data?.length).toBeGreaterThan(0), { timeout: 15_000 });
  expect(await posts()).toHaveLength(2);
}, 45_000);

it('renders actual window coefficients and computes three sampling parameter operations', async () => {
  mount(); await ready(); await tab('Windows');
  await select('Window type', 'blackmann');
  edit('Sample count N', measured.counts.length);
  await userEvent.click(button('Generate window'));
  await panel().findByText('Exact coefficients');
  compare((savedAnalyses()['Window generation'].result as { window: number[] }).window, measured.blackmann);
  await tab('Sampling');
  edit('FFT length', measured.x.length);
  edit('Proposed bin time', .6);
  await userEvent.click(button('Calculate bin time'));
  await panel().findByText('Adjustment result');
  expect(savedAnalyses()['Optimal FFT bin time'].result).toMatchObject({ sample_count: 16, adjusted_bin_time: 0.5 });
  await select('Sampling operation', 'Nearest power of two');
  edit('Integer value', measured.x.length - 1);
  await userEvent.click(button('Find nearest power'));
  await waitFor(() => expect(savedAnalyses()['Nearest power of two']?.result).toMatchObject({ nearest_power_of_two: 8 }));
  await select('Sampling operation', 'Integer-sample segment');
  edit('Requested segment size', 7.999);
  edit('Sample time dt', 1);
  await userEvent.click(button('Adjust segment'));
  await waitFor(() => expect(savedAnalyses()['Segment-size adjustment']?.result).toMatchObject({ adjusted_segment_size: 8, sample_count: 8 }));
  expect(await posts()).toEqual([
    { path: prefix + 'window', body: { n_samples: 8, window_type: 'blackmann' } },
    { path: prefix + 'sampling/optimal-bin-time', body: { fft_length: 8, proposed_bin_time: 0.6 } },
    { path: prefix + 'sampling/nearest-power-of-two', body: { value: 7 } },
    { path: prefix + 'sampling/segment-size', body: { segment_size: 7.999, dt: 1, tolerance: 0.01 } },
  ]);
}, 45_000);

it('computes actual Poisson and column-wise errors, then suppresses mismatched near-zero mean', async () => {
  mount(); await ready(); await tab('Errors');
  values('Poisson counts', measured.counts);
  await userEvent.click(button('Calculate Poisson errors'));
  await panel().findByText('Exact Poisson errors');
  compare((savedAnalyses()['Poisson errors'].result as { symmetric_error: number[] }).symmetric_error, measured.poisson);
  await select('Error operation', 'Column-wise standard error');
  edit('Sample matrix', measured.matrix.map(row => row.join(', ')).join('\n'));
  await userEvent.click(button('Calculate standard error'));
  await panel().findByText('Exact standard errors');
  const result = savedAnalyses()['Standard error'].result as { mean: number[]; standard_error: number[] };
  compare(result.mean, measured.mean); compare(result.standard_error, measured.sem);
  // Center the actually measured matrix to an arithmetic zero mean, then supply a mismatched reference.
  const contrast = measured.matrix[0][0] - measured.matrix[1][0];
  edit('Sample matrix', `${-contrast}\n${contrast}`);
  edit('Reference mean (optional)', '0.00000000005');
  expect(panel().getByText(/must match the arithmetic sample mean/)).toBeVisible();
  expect(button('Calculate standard error')).toBeDisabled();
  expect(await posts()).toEqual([
    { path: prefix + 'errors/poisson', body: { counts: measured.counts } },
    { path: prefix + 'errors/standard', body: { samples: measured.matrix, mean: null } },
  ]);
});

it('keeps pasted and loaded measured energy sources exclusive and binds actual source ID', async () => {
  const identity = (await dataApi.listEventLists()).data?.find(entry => entry.name === 'obs1')?.dataset_id;
  expect(identity).toBeTruthy();
  mount(); await ready(); await tab('Energy ranges');
  values('Energy values', measured.energies);
  await userEvent.click(button('Create energy ranges'));
  await panel().findByText('Exact energy ranges');
  compare((savedAnalyses()['Equal-count energy ranges'].result as { bin_edges: number[] }).bin_edges, measured.energy_edges);
  await select('Energy source', 'Loaded EventList');
  await select('Energy EventList', /obs1/);
  await userEvent.click(button('Create energy ranges'));
  await waitFor(() => expect(savedAnalyses()['Equal-count energy ranges'].result).toMatchObject({ provenance: { input_source: expect.objectContaining({ dataset_id: identity }) } }));
  expect(await posts()).toEqual([
    { path: prefix + 'energy-ranges', body: { n_ranges: 4, energies: measured.energies, event_list_name: null, energy_min: null, energy_max: null, energy_unit: 'keV' } },
    { path: prefix + 'energy-ranges', body: { n_ranges: 4, energies: null, event_list_name: 'obs1', expected_dataset_id: identity, energy_min: null, energy_max: null, energy_unit: 'keV' } },
  ]);
  await waitFor(() => expect(graphs()[0]?.data?.length).toBeGreaterThan(0), { timeout: 15_000 });
  const original = savedAnalyses()['Equal-count energy ranges'].result;
  const replacementId = await backend.command('replace-source');
  expect(replacementId).not.toBe(identity);
  await userEvent.click(button('Create energy ranges'));
  await panel().findByText(/removed or replaced/);
  expect(savedAnalyses()['Equal-count energy ranges'].result).toEqual(original);
  await userEvent.click(panel().getByRole('button', { name: 'Refresh event lists' }));
  await waitFor(() => expect(button('Create energy ranges')).toBeDisabled());
  expect(savedAnalyses()['Equal-count energy ranges'].result).toEqual(original);
  expect(panel().getByText(/Saved energy ranges are for a previous source/)).toBeVisible();
  await select('Energy EventList', /obs1/);
  await userEvent.click(button('Create energy ranges'));
  await waitFor(() => expect(savedAnalyses()['Equal-count energy ranges']?.result).toMatchObject({ source_dataset_id: replacementId }));
  expect(panel().queryByText(/Saved energy ranges are for a previous source/)).not.toBeInTheDocument();
}, 45_000);

it('reloads installed capabilities after actual backend replacement without a stale catalogue', async () => {
  mount(); await ready();
  expect((JSON.parse(await backend.command('submissions')) as { path: string }[]).filter(record => record.path === prefix + 'capabilities')).toHaveLength(1);
  await backend.restart();
  await ready();
  await waitFor(async () => {
    const records = JSON.parse(await backend.command('submissions')) as { path: string }[];
    expect(records.filter(record => record.path === prefix + 'capabilities')).toHaveLength(1);
  }, { timeout: 15_000 });
  expect(button('Rebin data')).toBeDisabled();
}, 45_000);

it('surfaces actual backend connection failure and leaves science actions disabled', async () => {
  expect(await backend.command('shutdown-listener')).toBe('listener closed');
  mount();
  expect(await screen.findByText(/Could not load runtime capabilities/, {}, { timeout: 20_000 })).toBeVisible();
  expect(button('Rebin data')).toBeDisabled();
}, 30_000);
