import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { existsSync, readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { analysisRuntimeState } from '@/api/projectResults';
import { setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { ioApi, type ExportableObject } from '@/api/ioApi';
import { dataApi } from '@/api/dataApi';
import IOPage from '@/pages/Utilities/IO';
import { checkedView } from '@/pages/Utilities/IO/StoredResults';
import { useUIStore } from '@/store/uiStore';
import previousMissionIdentity from '@/test/rxteIdentity.json';
import { missionBackend } from './missionBackend';

const backend = missionBackend({ generalIO: true });
const originalElectronApi = window.electronAPI;
type FileGrant = Awaited<ReturnType<NonNullable<typeof window.electronAPI>['saveGrantedFile']>>;
type Selection = NonNullable<FileGrant>;
type OpenOptions = Parameters<NonNullable<typeof window.electronAPI>['openGrantedFile']>[0];
type SaveOptions = Parameters<NonNullable<typeof window.electronAPI>['saveGrantedFile']>[0];

let nextOpen: Array<() => Promise<FileGrant>>;
let nextSave: Array<() => Promise<FileGrant>>;
let openOptions: OpenOptions[];
let saveOptions: SaveOptions[];

beforeAll(async () => { await backend.start(); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });
beforeEach(() => {
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
  nextOpen = [];
  nextSave = [];
  openOptions = [];
  saveOptions = [];
  // The headless renderer drives the real picker continuation with a native
  // grant issued by this disposable backend process (or a user cancellation).
  // Every HTTP operation still uses the real API, verified file capabilities,
  // production service, renderer state, and Plotly component.
  Object.defineProperty(window, 'electronAPI', {
    configurable: true,
    value: {
      ...originalElectronApi,
      openGrantedFile: async (options: OpenOptions) => {
        openOptions.push(options);
        const choice = nextOpen.shift();
        if (!choice) throw new Error('No file chosen for this test');
        const result = await choice();
        return result ? [result] : null;
      },
      saveGrantedFile: async (options: SaveOptions) => {
        saveOptions.push(options);
        const choice = nextSave.shift();
        if (!choice) throw new Error('No destination chosen for this test');
        return await choice();
      },
    },
  });
});
afterEach(() => {
  Object.defineProperty(window, 'electronAPI', { configurable: true, value: originalElectronApi });
});

async function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  await act(async () => {
    render(<QueryClientProvider client={client}>
      <BackendStatusProvider source={backend.source}>
        <MemoryRouter><IOPage /></MemoryRouter>
      </BackendStatusProvider>
    </QueryClientProvider>);
  });
}

const button = (name: string) => screen.getByRole('button', { name });
const field = (name: string) => screen.getByLabelText(name, { exact: true });
const tab = (name: string) => userEvent.click(screen.getByRole('tab', { name }));
const change = (label: string, value: string) => fireEvent.change(field(label), { target: { value } });
const requests = (route: string) => backend.ioCommand<Record<string, unknown>[]>({ action: 'requests', route });
const nativeGrant = (name: string, access: 'read' | 'write') =>
  backend.ioCommand<Selection>({ action: 'grant', name, access });

async function openFile(name: string) {
  const granted = await nativeGrant(name, 'read');
  nextOpen.push(async () => granted);
  await userEvent.click(button('Choose'));
  return granted;
}

async function destination(name: string) {
  const granted = await nativeGrant(name, 'write');
  nextSave.push(async () => granted);
  await userEvent.click(button('Choose destination'));
  await waitFor(() => expect(field('Destination')).toHaveValue(granted.path));
  return granted.path;
}

async function select(label: string, option: string | RegExp) {
  const control = await screen.findByLabelText(label, { exact: true });
  await waitFor(() => expect(control).not.toHaveAttribute('aria-disabled', 'true'));
  await userEvent.click(control);
  await userEvent.click(await screen.findByRole('option', { name: option }));
}

async function catalog() {
  const response = await ioApi.listExportableObjects();
  if (!response.success || !response.data) throw new Error(response.message);
  return response.data;
}

async function object(name: string): Promise<ExportableObject> {
  const entry = (await catalog()).objects.find(item => item.name === name);
  if (!entry) throw new Error(`Missing actual scientific output ${name}`);
  return entry;
}

async function chooseExport(name: string, format: string) {
  await select('Loaded object', new RegExp(`^${name} [(]`));
  await select('Format', format);
}

async function inspectNicer(name = 'nicer') {
  const selected = await openFile(name);
  await waitFor(() => expect(field('Scientific file')).toHaveValue(selected.path));
  await userEvent.click(button('Inspect file'));
  await screen.findByLabelText('File inspection result');
  return selected;
}

const epoch = '56658.000777592592592593';

it('lists actual capability matrix in an empty workspace and preserves the ingestion link', async () => {
  await backend.ioCommand({ action: 'empty' });
  try {
    await mount();
    expect(screen.getByRole('heading', { name: 'General I/O Functionality' })).toBeVisible();
    expect(screen.getByRole('link', { name: 'Data Ingestion' })).toHaveAttribute('href', '/data-ingestion');
    expect(screen.queryByText(/coming soon/i)).toBeNull();
    await tab('Export / conversion');
    expect(await screen.findByText('No compatible loaded objects are available to export.')).toBeVisible();
    expect(screen.getByText('Verified format compatibility')).toBeVisible();
    const available = await catalog();
    expect(available.objects).toEqual([]);
    expect(available.format_allowlist).toEqual(expect.arrayContaining(['csv', 'ecsv', 'fits', 'json']));
    expect(screen.getByText(/PICKLE:/i)).toBeVisible();
  } finally { await backend.ioCommand({ action: 'seed' }); }
});

it('inspects exact native NICER timing cards and keeps selection on cancellation or tab visit', async () => {
  await mount();
  const selected = await inspectNicer();
  expect(openOptions.at(-1)).toEqual({ title: 'Scientific file', filters: undefined });
  expect((await requests('inspect-file')).at(-1)).toEqual({ file_path: selected.path });
  expect(screen.getAllByText(epoch).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/CLOCKAPP=true/).length).toBeGreaterThan(0);
  expect(screen.getAllByText('EVENTS').length).toBeGreaterThan(0);
  nextOpen.push(async () => null);
  await userEvent.click(button('Choose'));
  expect(field('Scientific file')).toHaveValue(selected.path);
  expect(screen.getAllByText(epoch).length).toBeGreaterThan(0);
  await tab('RMF utilities');
  await tab('File inspector');
  expect(screen.getAllByText(epoch).some(cell => cell.closest('table') !== null)).toBe(true);
});

it('displays exact split measured RXTE time even when MJD metadata is absent', async () => {
  await mount();
  const selected = await openFile('timing');
  await waitFor(() => expect(field('Scientific file')).toHaveValue(selected.path));
  await userEvent.click(button('Inspect file'));
  expect(await screen.findByText(/TSTART=503797844.716118000000000001/)).toBeVisible();
  expect(screen.queryByText(/No unambiguous time-reference metadata was found/)).toBeNull();
});

it('inspects the official compressed NICER archive through a real read grant', async () => {
  await mount();
  const selected = await inspectNicer('compressed-nicer');
  expect(field('Scientific file')).toHaveValue(selected.path);
  expect(screen.getAllByText(epoch).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/compressed FITS archive was decoded/i).length).toBeGreaterThan(0);
  expect(screen.getByText('.evt.gz')).toBeVisible();
});

it('clears a completed real inspection as soon as the chosen file changes', async () => {
  await mount();
  await inspectNicer();
  const next = await openFile('timing');
  await waitFor(() => expect(field('Scientific file')).toHaveValue(next.path));
  expect(screen.queryByText(epoch)).toBeNull();
  expect(screen.getByText(/Choose a file to inspect/)).toBeVisible();
});

it('preserves actual successful inspection when a native file later becomes unreadable', async () => {
  await mount();
  await inspectNicer('selected');
  await backend.ioCommand({ action: 'corrupt-file' });
  await backend.ioCommand({ action: 'hold', route: 'inspect-file' });
  try {
    const total = (await requests('inspect-file')).length;
    await userEvent.click(button('Inspect file'));
    await backend.ioCommand({ action: 'wait' });
    expect(button('Inspecting…')).toBeDisabled();
    await backend.ioCommand({ action: 'release' });
    await waitFor(() => expect(button('Inspect file')).toBeEnabled());
    expect((await requests('inspect-file')).length).toBe(total + 1);
    const failure = analysisRuntimeState('File inspection').error;
    expect(failure).toBeTruthy();
    expect(screen.getByText(failure!)).toBeVisible();
    expect(screen.getAllByText(epoch).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/DATASUM\/CHECKSUM values were not verified/).length).toBeGreaterThan(0);
  } finally {
    await backend.ioCommand({ action: 'release' });
    await backend.ioCommand({ action: 'recover-file' });
  }
});

it('retains actual unitless NuSTAR EBOUNDS without inventing keV and invalidates on re-selection', async () => {
  await mount();
  await tab('RMF utilities');
  const unitless = await openFile('unitless');
  await waitFor(() => expect(field('RMF file')).toHaveValue(unitless.path));
  await userEvent.click(button('Inspect RMF'));
  expect(await screen.findByText('Energy range (unit not declared)')).toBeVisible();
  expect(screen.getByRole('columnheader', { name: 'Energy low' })).toBeVisible();
  expect(screen.queryByRole('columnheader', { name: 'Energy low (keV)' })).toBeNull();
  expect(openOptions.at(-1)).toEqual({ title: 'RMF file', filters: undefined });
  const alternate = await openFile('alternate');
  await waitFor(() => expect(field('RMF file')).toHaveValue(alternate.path));
  expect(screen.queryByLabelText('RMF inspection result')).toBeNull();
});

it('rejects fractional PI locally and plots genuine NuSTAR channel midpoints', async () => {
  await mount();
  await tab('RMF utilities');
  const source = await openFile('rmf');
  await waitFor(() => expect(field('RMF file')).toHaveValue(source.path));
  const reference = await backend.ioCommand<{ channels: number[]; energy: number[] }>({ action: 'reference' });
  const oldCount = (await requests('convert-pi')).length;
  change('PI values', `${reference.channels[0]}, 1.5`);
  expect(screen.getByText('PI value 2 must be a non-negative integer')).toBeVisible();
  expect(button('Convert PI values')).toBeDisabled();
  expect((await requests('convert-pi')).length).toBe(oldCount);
  change('PI values', reference.channels.join(', '));
  await userEvent.click(button('Convert PI values'));
  await screen.findByLabelText('PI conversion result');
  expect((await requests('convert-pi')).at(-1)).toEqual({
    pi_values: reference.channels, rmf_path: source.path,
  });
  await waitFor(() => {
    const graph = document.querySelector<HTMLElement & { data: unknown[]; layout: unknown }>('.js-plotly-plot');
    expect(graph?.data[0]).toMatchObject({ x: reference.channels, y: reference.energy });
    expect(graph?.layout).toMatchObject({ yaxis: { title: { text: 'Energy (keV)' } } });
  });
  await openFile('alternate');
  await waitFor(() => expect(screen.queryByLabelText('PI conversion result')).toBeNull());
});

it('binds native save extension, cancellation and actual grant failure before verified CSV output', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('events', 'CSV');
  await userEvent.click(field('Loaded object'));
  expect(screen.getByRole('option', { name: /not_tabular/ })).toHaveAttribute('aria-disabled', 'true');
  await userEvent.keyboard('{Escape}');
  expect(screen.getByText(/CSV scientific-data behavior:/)).toBeVisible();
  const entry = await object('events');
  const path = await destination('events.csv');
  expect(saveOptions.at(-1)).toEqual({ title: 'Export events', defaultPath: 'events.csv', filters: [{ name: 'CSV', extensions: ['csv'] }] });
  nextSave.push(async () => null);
  await userEvent.click(button('Choose destination'));
  expect(field('Destination')).toHaveValue(path);
  nextSave.push(() => nativeGrant('missing.ecsv', 'write'));
  await userEvent.click(button('Choose destination'));
  expect(await screen.findByText(/Could not (choose|open|save)|native save dialog/i)).toBeVisible();
  expect(field('Destination')).toHaveValue(path);
  await userEvent.click(button('Export'));
  expect(await screen.findByText('Reopened / verified')).toBeVisible();
  expect(existsSync(path)).toBe(true);
  expect(readFileSync(path, 'utf8').trimEnd().split('\n')).toHaveLength((entry.row_count ?? 0) + 1);
  expect((await requests('export')).at(-1)).toEqual({
    object_type: 'event_list', object_name: 'events', format: 'csv', destination_path: path,
    expected_result_id: entry.result_id,
  });
  await select('Format', 'FITS');
  expect(screen.getByText(`Previous successful export to ${path}`)).toBeVisible();
  expect(field('Destination')).toHaveValue('');
  expect(button('Export')).toBeDisabled();
});

it('verifies the actual cross spectrum ECSV and its recorded immutable identity', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('cross', 'ECSV');
  const entry = await object('cross');
  expect(await screen.findByText(`Spectrum result: ${entry.result_id}`)).toBeVisible();
  const path = await destination('cross.ecsv');
  await userEvent.click(button('Export'));
  expect(await screen.findByLabelText('Export verification metadata')).toBeVisible();
  expect(screen.getByText('stingray-explorer.spectrum-export.v1')).toBeVisible();
  expect(screen.getByText('Original metadata preserved')).toBeVisible();
  expect(screen.getByText('complex_components')).toBeVisible();
  expect(screen.getByText('result_identity_and_original_inputs')).toBeVisible();
  expect(screen.queryByText('h5py version')).toBeNull();
  expect(existsSync(path)).toBe(true);
  expect((await requests('export')).at(-1)).toEqual({
    object_type: 'spectrum', object_name: 'cross', expected_result_id: entry.result_id,
    format: 'ecsv', destination_path: path,
  });
});

it.each([
  ['QDP', 'qdp', 'power.qdp', 'qdp'],
  ['XSPEC', 'xspec', 'power-xspec.zip', 'zip'],
] as const)('exports the actual %s spectrum with original identity, axes and uncertainties', async (label, format, name, extension) => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('power', label);
  const entry = await object('power');
  expect(entry.formats).toContain(format);
  expect(await screen.findByText(`Spectrum result: ${entry.result_id}`)).toBeVisible();
  const path = await destination(name);
  expect(saveOptions.at(-1)).toEqual({
    title: 'Export power', defaultPath: `power.${extension}`,
    filters: [{ name: label, extensions: [extension] }],
  });
  await userEvent.click(button('Export'));
  expect(await screen.findByText('Reopened / verified')).toBeVisible();
  expect((await requests('export')).at(-1)).toEqual({
    object_type: 'spectrum', object_name: 'power', format, destination_path: path,
    expected_result_id: entry.result_id,
  });
  const verified = await backend.ioCommand<{ result_id: string; rows: number; sha256: string }>({
    action: 'verify-exchange', format,
  });
  expect(verified).toEqual({
    result_id: entry.result_id, rows: entry.row_count,
    sha256: createHash('sha256').update(readFileSync(path)).digest('hex'),
  });
});

it('exports real PRESTO counts and invalidates the destination when observation fields change', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('presto-curve', 'PRESTO');
  const entry = await object('presto-curve');
  expect(entry.formats).toContain('presto');
  expect(button('Choose destination')).toBeDisabled();
  expect(button('Export')).toBeDisabled();
  const fields = {
    'Target name': 'M82_ULX',
    'J2000 right ascension (deg)': '148.958375',
    'J2000 declination (deg)': '69.679444',
    'Lower energy (keV)': '2',
    'Upper energy (keV)': '8',
    'Field diameter (arcsec)': '3600',
  };
  for (const [label, value] of Object.entries(fields)) change(label, value);
  const cancelledPath = await destination('presto-curve.zip');
  expect(saveOptions.at(-1)).toEqual({
    title: 'Export presto-curve', defaultPath: 'presto-curve.zip',
    filters: [{ name: 'PRESTO', extensions: ['zip'] }],
  });
  change('Lower energy (keV)', '8');
  expect(field('Destination')).toHaveValue('');
  expect(button('Choose destination')).toBeDisabled();
  expect(button('Export')).toBeDisabled();
  change('Lower energy (keV)', '2');
  expect(button('Choose destination')).toBeEnabled();
  expect(button('Export')).toBeDisabled();
  const path = await destination('presto-revised.zip');
  await userEvent.click(button('Export'));
  expect(await screen.findByText('Reopened / verified')).toBeVisible();
  expect(existsSync(cancelledPath)).toBe(false);
  expect((await requests('export')).at(-1)).toEqual({
    object_type: 'lightcurve', object_name: 'presto-curve', format: 'presto',
    destination_path: path, expected_result_id: entry.result_id,
    presto: {
      target: 'M82_ULX', ra_deg: 148.958375, dec_deg: 69.679444,
      energy_min: 2, energy_max: 8, diameter_arcsec: 3600,
    },
  });
  const verified = await backend.ioCommand<{ result_id: string; rows: number; sha256: string }>({
    action: 'verify-exchange', format: 'presto',
  });
  expect(verified).toEqual({
    result_id: entry.result_id, rows: entry.row_count,
    sha256: createHash('sha256').update(readFileSync(path)).digest('hex'),
  });
  change('Field diameter (arcsec)', '3599');
  expect(field('Destination')).toHaveValue('');
  expect(button('Export')).toBeDisabled();
  expect(screen.getByText(`Previous successful export to ${path}`)).toBeVisible();
});

it.each([
  ['spectrum', 'power'],
  ['lightcurve', 'curve'],
  ['analysis_result', 'first'],
] as const)('requires a new destination when the real same-name %s identity changes', async (kind, name) => {
  await mount();
  await tab('Export / conversion');
  await chooseExport(name, 'ECSV');
  const original = await object(name);
  await destination('older.ecsv');
  await backend.ioCommand({ action: 'replace', kind });
  const replacement = await object(name);
  expect(replacement.result_id).not.toBe(original.result_id);
  await userEvent.click(button('Refresh'));
  expect(await screen.findByText(/selected result is no longer available/i)).toBeVisible();
  expect(field('Destination')).toHaveValue('');
  expect(button('Choose destination')).toBeDisabled();
  expect(button('Export')).toBeDisabled();
});

it('browses actual stored results read-only, preserves manual draft changes, and clears prior destination', async () => {
  await mount();
  const first = await object('first');
  const second = await object('second');
  await tab('Export / conversion');
  // Explicit manual export selection changes the workbench, unlike browsing.
  await chooseExport('second', 'ECSV');
  await destination('second.ecsv');
  act(() => resetWorkspaceChanges());
  await tab('Stored results');
  await select('Stored result', new RegExp(`first.*${first.result_id}`));
  expect(await screen.findByText(`Result ID ${first.result_id} · ${first.row_count} rows`)).toBeVisible();
  await userEvent.click(button('Export selected result'));
  expect(await screen.findByText(`Source result: ${first.result_id}`)).toBeVisible();
  expect(field('Destination')).toHaveValue('');
  expect(getWorkspaceChanges().dirty).toBe(false);
  await select('Loaded object', /^second /);
  expect(await screen.findByText(`Source result: ${second.result_id}`)).toBeVisible();
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it('exports real identified lightcurve through the selected result ID', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('curve', 'ECSV');
  const entry = await object('curve');
  const path = await destination('curve.ecsv');
  await userEvent.click(button('Export'));
  expect(await screen.findByText('Reopened / verified')).toBeVisible();
  expect((await requests('export')).at(-1)).toEqual({
    object_type: 'lightcurve', object_name: 'curve', expected_result_id: entry.result_id,
    format: 'ecsv', destination_path: path,
  });
  expect(existsSync(path)).toBe(true);
});

it('verifies real HDF5 output and retains its prior receipt after a genuine no-overwrite refusal', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('events', 'HDF5');
  const entry = await object('events');
  const path = await destination('events.hdf5');
  expect(saveOptions.at(-1)).toEqual({
    title: 'Export events', defaultPath: 'events.hdf5', filters: [{ name: 'HDF5', extensions: ['hdf5'] }],
  });
  await userEvent.click(button('Export'));
  expect(await screen.findByLabelText('Export verification metadata')).toBeVisible();
  expect(screen.getByText('stingray-explorer.hdf5.v1')).toBeVisible();
  expect(screen.getByText('stingray_explorer/table')).toBeVisible();
  expect(screen.getByText('object_metadata_gti_and_provenance')).toBeVisible();
  expect((await requests('export')).at(-1)).toEqual({
    object_type: 'event_list', object_name: 'events', expected_result_id: entry.result_id,
    format: 'hdf5', destination_path: path,
  });
  const original = readFileSync(path);
  await userEvent.click(button('Export'));
  expect(await screen.findByText(/already exists/i)).toBeVisible();
  expect(screen.getByText(`Previous successful export to ${path}`)).toBeVisible();
  expect(screen.getByText('stingray-explorer.hdf5.v1')).toBeVisible();
  expect(readFileSync(path)).toEqual(original);
});

it('displays the actual per-object HDF5 compatibility reason for measured integer Quantity metadata', async () => {
  await mount();
  await tab('Export / conversion');
  await select('Loaded object', /^integer_quantity /);
  const entry = await object('integer_quantity');
  const reason = entry.format_reasons?.hdf5;
  expect(reason).toContain('integer or boolean Quantity');
  expect(await screen.findByText(new RegExp('integer or boolean Quantity'))).toBeVisible();
  await userEvent.click(field('Format'));
  expect(screen.getByRole('option', { name: 'FITS' })).toBeVisible();
  expect(screen.queryByRole('option', { name: 'HDF5' })).toBeNull();
});

it('saves an explicitly named real FPMA DET3 calibration without overwriting its measured source', async (context) => {
  const lists = await dataApi.listEventLists();
  const source = lists.data?.find(item => item.name === 'fpma-det3');
  if (!source) context.skip('Verified optional NuSTAR observation unavailable');
  if (!source?.dataset_id) throw new Error('Missing real NuSTAR source identity');
  await mount();
  await tab('RMF utilities');
  const response = await openFile('rmf');
  await select('Source EventList', /^fpma-det3 /);
  await userEvent.click(button('Preview conversion'));
  expect(await screen.findByText(/no object was saved and the source was not modified/)).toBeVisible();
  expect((await requests('convert-event-list')).at(-1)).toEqual({
    event_list_name: 'fpma-det3', expected_dataset_id: source.dataset_id,
    rmf_path: response.path, save_as: null,
  });
  change('Save as (new EventList name)', 'fpma-det3');
  expect(screen.getByText('Destination name must differ from the source EventList')).toBeVisible();
  expect(button('Convert and save derived EventList')).toBeDisabled();
  change('Save as (new EventList name)', 'events');
  expect(screen.getByText(/events.*already exists/)).toBeVisible();
  change('Save as (new EventList name)', 'calibrated-det3');
  await userEvent.click(button('Convert and save derived EventList'));
  expect(await screen.findByText('Saved calibrated-det3 with 7,282 events')).toBeVisible();
  expect((await requests('convert-event-list')).at(-1)).toEqual({
    event_list_name: 'fpma-det3', expected_dataset_id: source.dataset_id,
    rmf_path: response.path, save_as: 'calibrated-det3',
  });
  await waitFor(() => expect(button('Convert and save derived EventList')).toBeDisabled());
  const current = (await dataApi.listEventLists()).data ?? [];
  expect(current.find(item => item.name === 'fpma-det3')?.dataset_id).toBe(source.dataset_id);
  expect(current.find(item => item.name === 'calibrated-det3')?.dataset_id).not.toBe(source.dataset_id);
});

it('imports actual exact integer and masked arrival cells by the real receipt and preserves the name draft', async () => {
  await mount();
  act(() => setWorkspaceFields({ 'GeneralIO/importTable:name': 'verified-measured' }));
  await tab('Export / conversion');
  await chooseExport('measured <b>raw</b>', 'JSON');
  const path = await destination('measured-table.json');
  await userEvent.click(button('Export'));
  expect(await screen.findByText('Reopened / verified')).toBeVisible();
  const actual = readFileSync(path);
  const digest = createHash('sha256').update(actual).digest('hex');
  expect(screen.getByText(`SHA-256 ${digest}`)).toBeVisible();
  await userEvent.click(button('Use this checksum for import'));
  expect(await screen.findByLabelText('Expected SHA-256')).toHaveValue(digest);
  expect(field('Imported result name')).toHaveValue('verified-measured');
  const selected = await openFile('measured-table.json');
  expect(selected.path).toBe(path);
  await userEvent.click(button('Verify and import'));
  const preview = await screen.findByLabelText('Verified table preview');
  const reference = await backend.ioCommand<{ table_preview: string }>({ action: 'reference' });
  expect(within(preview).getByText(reference.table_preview)).toBeVisible();
  expect(within(preview).getByText(/measured <b>raw<\/b>/)).toBeVisible();
  expect(preview.querySelector('b')).toBeNull();
  expect(within(preview).getByText('ns')).toBeVisible();

  const item = await object('verified-measured');
  if (!item.result_id) throw new Error('Missing actual imported result identity');
  const verified = await ioApi.inspectTable(item.name, item.result_id);
  const actualView = checkedView(item, verified);
  expect(actualView.provenance.input_source.sha256).toBe(digest);

  const unrelated = await ioApi.importTable({
    file_path: selected.path, file_grant: selected.grant, sha256: digest, output_name: 'verified-copy',
  });
  expect(unrelated.success).toBe(true);
  expect(() => checkedView(item, unrelated)).toThrow(/changed/);
  const other = await object('verified-copy');
  const otherView = checkedView(other, unrelated);
  expect(otherView.columns[0].preview).toBe(reference.table_preview);
  // Exercise each isolated authority mismatch with actual identities from
  // the live imports and the captured previous RXTE backend session.
  for (const change of [
    { name: otherView.name }, { result_id: otherView.result_id },
    { backend_session_id: previousMissionIdentity.products.original.product.backend_session_id },
  ]) {
    expect(() => checkedView(item, { ...verified, data: { ...actualView, ...change } })).toThrow(/changed/);
  }

  await tab('Stored results');
  await select('Stored result', new RegExp(`^verified-measured.*${item.result_id}`));
  expect(await screen.findByText(reference.table_preview)).toBeVisible();
  await userEvent.click(button('Export selected result'));
  await select('Format', 'JSON');
  const recovered = await destination('recovered-table.json');
  await userEvent.click(button('Export'));
  expect(await screen.findByText('Reopened / verified')).toBeVisible();
  expect(readFileSync(recovered)).toEqual(actual);
});

it('writes and verifies the standalone Python adapter through a real granted destination', async () => {
  await mount();
  act(() => setWorkspaceFields({ 'GeneralIO/importTable:name': 'measured-name-draft' }));
  const original = workspaceSession().fields['GeneralIO/importTable:name'];
  await tab('Import table');
  const grant = await nativeGrant('adapter.py', 'write');
  nextSave.push(async () => grant);
  await userEvent.click(button('Save Python adapter'));
  const notice = await screen.findByText(/Module SHA-256/);
  const digest = createHash('sha256').update(readFileSync(grant.path)).digest('hex');
  expect(notice).toHaveTextContent(digest);
  expect(saveOptions.at(-1)).toEqual({
    title: 'Save Python table adapter', defaultPath: 'explorer_tables.py',
    filters: [{ name: 'Python', extensions: ['py'] }],
  });
  expect(workspaceSession().fields['GeneralIO/importTable:name']).toBe(original);
  let restarting!: Promise<void>;
  await act(async () => { restarting = backend.restart(); await Promise.resolve(); });
  try {
    await waitFor(() => expect(button('Save Python adapter')).toBeDisabled());
  } finally {
    await act(async () => { await restarting; });
  }
  await waitFor(() => expect(button('Save Python adapter')).toBeEnabled());
  expect(workspaceSession().fields['GeneralIO/importTable:name']).toBe(original);
});

function heldSelection(value: Selection) {
  let complete: (() => void) | undefined;
  const wait = new Promise<FileGrant>(resolve => { complete = () => resolve(value); });
  return { choose: () => wait, complete: () => complete?.() };
}

it('keeps the newest authentic destination when two dialogs resolve out of order', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('power', 'ECSV');
  const olderGrant = await nativeGrant('older.ecsv', 'write');
  const newerGrant = await nativeGrant('newer.ecsv', 'write');
  const older = heldSelection(olderGrant);
  const newer = heldSelection(newerGrant);
  nextSave.push(older.choose, newer.choose);
  await userEvent.click(button('Choose destination'));
  await userEvent.click(button('Choose destination'));
  await act(async () => { newer.complete(); });
  expect(field('Destination')).toHaveValue(newerGrant.path);
  await act(async () => { older.complete(); });
  expect(field('Destination')).toHaveValue(newerGrant.path);
});

it('ignores a real native grant completed after the source spectrum is replaced', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('power', 'ECSV');
  const previous = await object('power');
  const grant = await nativeGrant('older.ecsv', 'write');
  const held = heldSelection(grant);
  nextSave.push(held.choose);
  await userEvent.click(button('Choose destination'));
  await backend.ioCommand({ action: 'replace', kind: 'spectrum' });
  await userEvent.click(button('Refresh'));
  expect(await screen.findByText(/selected result is no longer available/i)).toBeVisible();
  await chooseExport('power', 'ECSV');
  const result = await object('power');
  expect(result.result_id).not.toBe(previous.result_id);
  expect(await screen.findByText(`Spectrum result: ${result.result_id}`)).toBeVisible();
  await act(async () => { held.complete(); });
  expect(field('Destination')).toHaveValue('');
  expect(button('Export')).toBeDisabled();
});

it('invalidates native destination and real catalogue on a process restart', async () => {
  await mount();
  await tab('Export / conversion');
  await chooseExport('power', 'ECSV');
  const previous = await object('power');
  const path = await destination('older.ecsv');
  expect(button('Export')).toBeEnabled();
  await act(async () => { await backend.restart(); });
  await screen.findByLabelText('Loaded object');
  expect(screen.queryByDisplayValue(path)).toBeNull();
  expect(screen.queryByText(`Spectrum result: ${previous.result_id}`)).toBeNull();
  const result = await object('power');
  expect(result.result_id).not.toBe(previous.result_id);
  await chooseExport('power', 'ECSV');
  expect(field('Destination')).toHaveValue('');
  expect(button('Export')).toBeDisabled();
});

it('ignores held actual catalogue response from an earlier backend generation', async () => {
  const previous = await object('power');
  await backend.ioCommand({ action: 'hold', route: 'exportable-objects' });
  try {
    await mount();
    await tab('Export / conversion');
    await backend.ioCommand({ action: 'wait' });
    await act(async () => { await backend.restart(); });
    const latest = await object('power');
    expect(latest.result_id).not.toBe(previous.result_id);
    await chooseExport('power', 'ECSV');
    expect(await screen.findByText(`Spectrum result: ${latest.result_id}`)).toBeVisible();
    expect(screen.queryByText(`Spectrum result: ${previous.result_id}`)).toBeNull();
  } finally { await backend.ioCommand({ action: 'release' }); }
});

it('rejects a native file grant completed after an epoch changes before a new display', async () => {
  await mount();
  const previous = await inspectNicer();
  const chosen = await nativeGrant('timing', 'read');
  const held = heldSelection(chosen);
  nextOpen.push(held.choose);
  await userEvent.click(button('Choose'));
  const epochBefore = await backend.source.getBackendStatus();
  await act(async () => {
    publishBackendEpoch(epochBefore.generation + 1, false);
    held.complete();
  });
  expect(field('Scientific file')).toHaveValue(previous.path);
  expect(screen.getAllByText(epoch).length).toBeGreaterThan(0);
  // Repair the renderer's test-only observation of the lifecycle through an
  // actual process restart before the next case.
  await act(async () => { await backend.restart(); });
});

it('reports optional HDF5 as unavailable when the actual running backend lacks h5py', async (context) => {
  const available = await catalog();
  if (available.capability_matrix.event_list.hdf5.supported) {
    context.skip('Run against the isolated native Python installation without optional h5py');
  }
  await mount();
  await tab('Export / conversion');
  await select('Loaded object', /^events /);
  expect(await screen.findAllByText(/HDF5 export requires the optional 'h5py'/)).not.toHaveLength(0);
  await userEvent.click(field('Format'));
  expect(screen.getByRole('option', { name: 'FITS' })).toBeVisible();
  expect(screen.queryByRole('option', { name: 'HDF5' })).toBeNull();
});
