import { afterAll, beforeAll, beforeEach, expect, it } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { dataApi } from '@/api/dataApi';
import { gtiApi } from '@/api/gtiApi';
import { savedAnalyses } from '@/api/projectResults';
import GTIPage from '@/pages/Utilities/GTI';
import { exposureChunkTrace, intervalTrace } from '@/pages/Utilities/GTI/GtiCommon';
import { modelingBackend } from './modelingBackend';

const backend = modelingBackend('tests.serve_utility_forms');
const prefix = '/api/utilities/gti/';
let measured: { time: number[]; gti: [number, number][]; mask: boolean[]; mjdref: number };
beforeAll(async () => {
  await backend.start();
  measured = JSON.parse(await backend.command('reference'));
});
beforeEach(async () => { expect(await backend.command('seed')).toBe('seeded'); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      <MemoryRouter><GTIPage /></MemoryRouter>
    </BackendStatusProvider>
  </QueryClientProvider>);
}
const panel = () => within(screen.getByRole('tabpanel'));
const button = (name: string) => panel().getByRole('button', { name });
const edit = (name: string, value: string) => fireEvent.change(panel().getByLabelText(name), { target: { value } });
const tab = (name: string) => userEvent.click(screen.getByRole('tab', { name }));
async function select(label: string, option: RegExp) {
  const input = await panel().findByLabelText(label);
  await waitFor(() => expect(input).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(input);
  await userEvent.click(await screen.findByRole('option', { name: option }));
}
async function posts() {
  return (JSON.parse(await backend.command('submissions')) as { path: string; body: Record<string, unknown> | null }[])
    .filter(record => record.body !== null);
}

it('explains effective GTIs with the actual empty catalogue and blocks malformed input before submission', async () => {
  expect(await backend.command('clear')).toBe('cleared');
  mount();
  expect(screen.getByRole('heading', { name: 'GTI Functionality' })).toBeVisible();
  expect(screen.getByText(/does not infer good time from the first and last event/i)).toBeVisible();
  expect((await screen.findAllByText(/No event lists loaded/)).length).toBeGreaterThan(0);
  expect(button('Inspect effective GTIs')).toBeDisabled();
  await tab('Edit & validate');
  edit('Manual GTIs', '0, 10\n9, 12');
  expect(panel().getByText(/row 2: overlaps row 1/)).toBeVisible();
  expect(button('Validate rows')).toBeDisabled();
  edit('Manual GTIs', '4, 4');
  expect(panel().getByText(/stop must be greater than start/)).toBeVisible();
  expect(await posts()).toEqual([]);
});

it('inspects actual exposure, keeps row handoffs, and runs exact set and complement operations', async () => {
  const catalog = (await dataApi.listEventLists()).data ?? [];
  const identity = catalog.find(entry => entry.name === 'obs1')?.dataset_id;
  expect(identity).toBeTruthy();
  mount();
  await select('Event list to inspect', /obs1/);
  await userEvent.click(button('Inspect effective GTIs'));
  const table = await panel().findByRole('table', { name: 'Effective GTIs — exact intervals' });
  expect(within(table).getByText('12')).toBeVisible();
  expect(savedAnalyses()['Inspect GTIs'].result).toMatchObject({
    source_dataset_id: identity, event_count: measured.time.length,
    total_exposure_s: 18, mjdref: measured.mjdref, lengths_s: [10, 8],
  });
  await waitFor(() => {
    const plot = panel().getByRole('table', { name: 'Effective GTIs — exact intervals' }).parentElement?.parentElement?.parentElement;
    expect(plot).toBeTruthy();
    const graph = document.querySelector<HTMLElement & { data?: { base: number[]; x: number[] }[] }>('.js-plotly-plot');
    expect(graph?.data?.[0]).toMatchObject({ base: [0, 12], x: [10, 8] });
  }, { timeout: 15_000 });
  await tab('Edit & validate');
  await userEvent.click(button('Use inspected effective GTIs from obs1'));
  expect(panel().getByLabelText('Manual GTIs')).toHaveValue('0, 10\n12, 20');
  await select('Time reference', /Relative seconds/);
  await userEvent.click(button('Validate rows'));
  await panel().findByText(/All rows are finite/);
  await userEvent.click(button('Use validated rows in compatible tools'));
  await tab('Set operations & BTIs');
  expect(panel().getByLabelText('Left / good GTIs')).toHaveValue('0, 10\n12, 20');
  expect(panel().getByLabelText('Time reference')).toHaveTextContent('Relative seconds');
  edit('Right GTIs', '5, 8\n20, 25');
  await select('Set operation', /Union/);
  await userEvent.click(button('Compute set result'));
  await waitFor(() => expect(savedAnalyses()['GTI set operation']?.result).toMatchObject({
    intervals: [{ start: 0, stop: 10 }, { start: 12, stop: 25 }],
  }));
  edit('Observation start (s)', '0');
  edit('Observation stop (s)', '20');
  await userEvent.click(button('Generate BTIs'));
  await waitFor(() => expect(savedAnalyses()['Generate bad-time intervals']?.result).toMatchObject({ intervals: [{ start: 10, stop: 12 }] }));
  await tab('Segmentation');
  expect(panel().getByLabelText('GTIs to segment')).toHaveValue('0, 10\n12, 20');
  await tab('Mask & save');
  expect(panel().getByLabelText('Requested mask GTIs')).toHaveValue('');
  expect(await posts()).toEqual([
    { path: prefix + 'inspect', body: { event_list_name: 'obs1', expected_dataset_id: identity } },
    { path: prefix + 'validate', body: { gtis: measured.gti, time_reference: 'relative_seconds' } },
    { path: prefix + 'set-operation', body: { left_gtis: measured.gti, right_gtis: [[5, 8], [20, 25]], operation: 'union', time_reference: 'relative_seconds' } },
    { path: prefix + 'bad-time-intervals', body: { gtis: measured.gti, start_time: 0, stop_time: 20, time_reference: 'relative_seconds' } },
  ]);
}, 45_000);

it('keeps inspected rows after the actual source is removed, with provenance and no new result', async () => {
  mount();
  await select('Event list to inspect', /obs1/);
  await userEvent.click(button('Inspect effective GTIs'));
  await panel().findByRole('table', { name: 'Effective GTIs — exact intervals' });
  const original = savedAnalyses()['Inspect GTIs'];
  expect(await backend.command('remove-source')).toBe('removed');
  await userEvent.click(button('Inspect effective GTIs'));
  await panel().findByText(/not found|replaced/i);
  expect(panel().getByRole('table', { name: 'Effective GTIs — exact intervals' })).toBeVisible();
  expect(savedAnalyses()['Inspect GTIs'].result).toEqual(original.result);
});

it('decimates thousands of genuine selected GTI windows only in the plot', async () => {
  expect(await backend.command('dense-source')).toBe('dense');
  mount();
  await select('Event list to inspect', /dense/);
  await userEvent.click(button('Inspect effective GTIs'));
  await panel().findByRole('table', { name: 'Effective GTIs — exact intervals' });
  const result = savedAnalyses()['Inspect GTIs'].result as { intervals: unknown[]; plot: { source_points: number; stride: number; starts: number[] } };
  expect(result.intervals).toHaveLength(5001);
  expect(result.plot.source_points).toBe(5001);
  expect(result.plot.stride).toBe(2);
  await waitFor(() => {
    const graph = document.querySelector<HTMLElement & { data?: { base: number[] }[] }>('.js-plotly-plot');
    expect(graph?.data?.[0].base).toEqual(result.plot.starts);
    expect(graph?.data?.[0].base).toHaveLength(2501);
  }, { timeout: 20_000 });
}, 45_000);

it('binds inspected GTIs and actual mask previews to source identities, rejects duplicate save, and saves measured events', async () => {
  const catalog = (await dataApi.listEventLists()).data ?? [];
  const identity = catalog.find(entry => entry.name === 'obs1')?.dataset_id;
  mount();
  await select('Event list to inspect', /obs1/);
  await userEvent.click(button('Inspect effective GTIs'));
  await panel().findByRole('table', { name: 'Effective GTIs — exact intervals' });
  await tab('Mask & save');
  await select('Source event list', /existing/);
  expect(button('Use inspected effective GTIs from obs1')).toBeDisabled();
  expect(panel().getByText(/belong to obs1, not existing/)).toBeVisible();
  expect(panel().getByLabelText('Requested mask GTIs')).toHaveValue('');
  await select('Source event list', /obs1/);
  edit('Requested mask GTIs', '1, 11');
  await userEvent.click(button('Preview mask'));
  const maskTable = await panel().findByRole('table', { name: 'Exact mask preview' });
  expect(within(maskTable).getAllByText('false').length).toBeGreaterThan(0);
  expect(panel().getByText(/were clipped to the source EventList/)).toBeVisible();
  expect(savedAnalyses()['Preview GTI mask'].result).toMatchObject({
    source_dataset_id: identity, retained_exposure_s: 9,
    mask_preview: { time: measured.time, retained: measured.mask },
  });
  edit('Save as EventList name', 'existing');
  expect(panel().getByText('An EventList with this name already exists')).toBeVisible();
  expect(button('Save as new EventList')).toBeDisabled();
  edit('Save as EventList name', 'race-name');
  expect(await backend.command('race-name')).toBe('created');
  await userEvent.click(button('Save as new EventList'));
  await panel().findByText(/race-name.*already exists/);
  expect(panel().getByRole('table', { name: 'Exact mask preview' })).toBeVisible();
  edit('Save as EventList name', 'derived');
  edit('Requested mask GTIs', '1, 8');
  expect(panel().getByText(/Preview again before saving/)).toBeVisible();
  expect(button('Save as new EventList')).toBeDisabled();
  edit('Requested mask GTIs', '1, 11');
  await userEvent.click(button('Save as new EventList'));
  await waitFor(() => expect(savedAnalyses()['Save filtered EventList']?.result).toMatchObject({
    source_dataset_id: identity, destination_name: 'derived', retained_event_count: measured.mask.filter(Boolean).length,
  }));
  const derived = JSON.parse(await backend.command('derived-reference'));
  expect(derived.time).toEqual(measured.time.filter((_, i) => measured.mask[i]));
  expect(derived.gti).toEqual([[1, 10]]);
  expect(derived.id).not.toBe(identity);
  expect((await dataApi.listEventLists()).data?.some(entry => entry.name === 'derived' && entry.dataset_id === derived.id)).toBe(true);
  expect((await posts()).filter(record => record.path === prefix + 'mask/save')).toEqual([
    { path: prefix + 'mask/save', body: { event_list_name: 'obs1', expected_dataset_id: identity, gtis: [[1, 11]], destination_name: 'race-name' } },
    { path: prefix + 'mask/save', body: { event_list_name: 'obs1', expected_dataset_id: identity, gtis: [[1, 11]], destination_name: 'derived' } },
  ]);
}, 45_000);

it('runs fixed and exposure segmentation on selected observation windows and rejects an oversized segment', async () => {
  mount();
  await tab('Segmentation');
  edit('GTIs to segment', '0, 10\n20, 35');
  await select('Time reference', /Relative seconds/);
  edit('Segment size (s)', '100');
  expect(panel().getByText('Segment size exceeds every GTI length')).toBeVisible();
  expect(button('Generate fixed segments')).toBeDisabled();
  edit('Segment size (s)', '6');
  await userEvent.click(button('Generate fixed segments'));
  await panel().findByRole('table', { name: 'Fixed segments — exact intervals' });
  expect(savedAnalyses()['Generate fixed segments'].result).toMatchObject({
    intervals: [{ start: 0, stop: 6 }, { start: 20, stop: 26 }, { start: 26, stop: 32 }],
    segmented_exposure_s: 18, unused_exposure_s: 7,
  });
  edit('Exposure per chunk (s)', '8');
  edit('Start new chunk when GTI gap exceeds (s)', '2');
  await userEvent.click(button('Split by exposure'));
  await panel().findByRole('table', { name: 'Exposure chunks — exact intervals' });
  expect(savedAnalyses()['Split GTIs by exposure'].result).toMatchObject({ source_exposure_s: 25, output_exposure_s: 25 });
  expect(await posts()).toEqual([
    { path: prefix + 'segment/fixed', body: { gtis: [[0, 10], [20, 35]], segment_size: 6, time_reference: 'relative_seconds' } },
    { path: prefix + 'segment/exposure', body: { gtis: [[0, 10], [20, 35]], exposure_per_chunk: 8, new_interval_if_gti_sep: 2, time_reference: 'relative_seconds' } },
  ]);
});


it('plots each measured exposure interval with its own backend duration and shared chunk index', async () => {
  mount();
  await tab('Segmentation');
  const [[start, stop], second] = measured.gti;
  const selected = [[start, start + 3], [start + 4, stop], second];
  edit('GTIs to segment', selected.map(row => row.join(', ')).join('\n'));
  await select('Time reference', /Relative seconds/);
  edit('Exposure per chunk (s)', '9');
  await userEvent.click(button('Split by exposure'));
  await panel().findByRole('table', { name: 'Exposure chunks — exact intervals' });
  expect(savedAnalyses()['Split GTIs by exposure'].result).toMatchObject({
    chunks: [
      { chunk_index: 1, intervals: [{ start: 0, stop: 3, length_s: 3 }, { start: 4, stop: 10, length_s: 6 }] },
      { chunk_index: 2, intervals: [{ start: 12, stop: 20, length_s: 8 }] },
    ], source_exposure_s: 17, output_exposure_s: 17,
  });
  await waitFor(() => {
    const graph = document.querySelector<HTMLElement & { data?: { base: number[]; x: number[]; y: number[] }[] }>('.js-plotly-plot');
    expect(graph?.data?.[0]).toMatchObject({ base: [0, 4, 12], x: [3, 6, 8], y: [1, 1, 2] });
  }, { timeout: 15_000 });
}, 45_000);


it('keeps bounded measured exposure plot durations aligned to flattened interval stride', async () => {
  const [[start], [secondStart]] = measured.gti;
  const gtis: [number, number][] = [[start, start + 5 + 1 / 1024], [secondStart, secondStart + 5 + 1 / 1024]];
  const response = await gtiApi.exposureSegments({
    gtis, exposure_per_chunk: 1 / 512, time_reference: 'relative_seconds',
  });
  expect(response.success).toBe(true);
  const result = response.data!;
  expect(result.output_exposure_s).toBe(10 + 1 / 512);
  expect(result.plot.source_points).toBeGreaterThan(5000);
  expect(result.plot.stride).toBeGreaterThan(1);
  const expected = result.chunks.flatMap(chunk => chunk.intervals.map(row => ({
    ...row, chunkIndex: chunk.chunk_index,
  }))).filter((_, index) => index % result.plot.stride === 0);
  expect(new Set(expected.map(row => row.length_s)).size).toBeGreaterThan(1);
  expect(exposureChunkTrace(result, 'Measured exposure')[0]).toMatchObject({
    base: expected.map(row => row.start), x: expected.map(row => row.length_s),
    y: expected.map(row => row.chunkIndex),
  });
}, 45_000);

it('uses sanitized lengths from a deliberately corrupted stored interval rather than overflowing on render', async () => {
  const response = await gtiApi.validate({ gtis: measured.gti, time_reference: 'absolute_mission_time' });
  expect(response.success).toBe(true);
  const result = response.data!;
  // Deliberately malformed historical serialization of the first real row.
  const payload = { ...result, intervals: [{ ...result.intervals[0], start: -1e308, stop: 1e308, length_s: null }],
    lengths_s: [null], plot: { ...result.plot, starts: [-1e308], stops: [1e308], interval_indices: [1] } };
  const trace = intervalTrace(payload, 'Malformed archived GTI')[0] as { x: unknown[] };
  expect(trace.x).toEqual([null]);
  expect(JSON.stringify(trace)).not.toContain('Infinity');
});
