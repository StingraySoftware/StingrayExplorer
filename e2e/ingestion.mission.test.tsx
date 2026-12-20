/** Renderer ingestion races, selection, and exports against actual mission routes. */
import { act, screen, waitFor, within, cleanup, render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import { StrictMode, useState } from 'react';
import { Link, MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { existsSync, statSync } from 'node:fs';
import { basename } from 'node:path';
import { dataApi } from '@/api/dataApi';
import GTIPage from '@/pages/Utilities/GTI';
import DataIngestionPage, { getLastLoadedFiles, mergeGrantedSelections, saveLastLoadedFiles } from '@/pages/DataIngestion';
import LightcurveFilePanel from '@/pages/DataIngestion/LightcurveFilePanel';
import { renderWithProviders } from '@/test/testUtils';
import { BackendStatusProvider } from '@/context/BackendContext';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { useUIStore } from '@/store/uiStore';
import { useJobStore } from '@/store/jobStore';
import { useJobStream } from '@/hooks/useJobStream';
import { jobApi } from '@/api/jobApi';
import { lightcurveApi } from '@/api/lightcurveApi';
import { ioApi } from '@/api/ioApi';
import type { GrantedFileSelection } from '@/components/utilities/GrantedFileField';
import { ingestionBackend, type SelectionKey } from './ingestionBackend';

const largeSource = '/Volumes/data/StingrayExplorer/mission-observations/nicer/1200120106-zenodo-v1/ni1200120106_0mpu7_cl_bary.evt';
const largeAvailable = existsSync(largeSource);
const backend = ingestionBackend(largeAvailable ? largeSource : undefined);
const sizePath = '/api/data/check-size';
const listPath = '/api/data/';
const jobPath = '/api/jobs/submit-load';
const metadataPath = '/api/data/metadata';
const exportPath = '/api/utilities/io/exportable-objects';
const nicerName = 'ni2300020114_0mpu7_cl.evt.gz';
const rxteName = 'xte_gx_test.evt.gz';
const nustarArchive = 'nu30001023002A01_cl.evt.gz';
const nustarAvailable = existsSync(`python-backend/tests/fixtures/${nustarArchive}`) ||
  existsSync(`/Volumes/data/StingrayExplorer/mission-observations/nustar/30001023002/${nustarArchive}`);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(yes => { resolve = yes; });
  return { promise, resolve };
}

type Ticket = {
  keys: SelectionKey[];
  issued: ReturnType<typeof deferred<GrantedFileSelection[]>>;
  gate: ReturnType<typeof deferred<void>> | null;
};
const queue: Ticket[] = [];
const tickets: Ticket[] = [];
const openOptions: unknown[] = [];
const saveOptions: unknown[] = [];
let savedPath: string | null;
let fileExistsChecks = 0;
let portGate: ReturnType<typeof deferred<void>> | null;
let portEntered: ReturnType<typeof deferred<void>> | null;
const originalElectronApi = window.electronAPI;

function choose(keys: SelectionKey[], paused = false) {
  const ticket: Ticket = { keys, issued: deferred<GrantedFileSelection[]>(), gate: paused ? deferred<void>() : null };
  queue.push(ticket);
  tickets.push(ticket);
  return { issued: ticket.issued.promise, release: () => ticket.gate?.resolve() };
}

// Models the user selecting an already-known real observation in the native
// chooser. Every file authority comes from the isolated Python session. Only
// delivery time is controlled to reproduce the actual UI races.
function installChooser() {
  Object.defineProperty(window, 'electronAPI', { configurable: true, value: {
    openGrantedFile: async (options: unknown) => {
      openOptions.push(options);
      const ticket = queue.shift();
      if (!ticket) throw new Error('No observation selected for this native dialog');
      const selection = await backend.select(...ticket.keys);
      ticket.issued.resolve(selection);
      await ticket.gate?.promise;
      return selection;
    },
    saveGrantedFile: async (options: unknown) => {
      saveOptions.push(options);
      const selection = await backend.save();
      savedPath = selection.path;
      return selection;
    },
    getBackendPort: async () => {
      const port = backend.port();
      const pending = portGate;
      portGate = null;
      if (pending) { portEntered?.resolve(); await pending.promise; }
      return port;
    },
    fileExists: () => { fileExistsChecks += 1; throw new Error('History must request new authority'); },
  } });
}

function mount(ui = <DataIngestionPage />) {
  return renderWithProviders(<BackendStatusProvider source={backend.source}>{ui}</BackendStatusProvider>);
}

function ImportMenuHarness() {
  const navigate = useNavigate();
  const location = useLocation();
  const [visible, setVisible] = useState(true);
  return <>
    <button onClick={() => void navigate('/data-ingestion', { state: { nativeImportRequest: 'native-import-1', preserved: 'context' } })}>Native import command</button>
    <button onClick={() => setVisible(value => !value)}>Toggle ingestion page</button>
    <output data-testid="navigation-state">{JSON.stringify(location.state)}</output>
    {visible ? <DataIngestionPage /> : null}
  </>;
}

function LiveJobs({ children }: { children: React.ReactNode }) {
  useJobStream();
  return children;
}

const browse = () => screen.getByRole('button', { name: 'Browse Files' });
const load = () => screen.getByRole('button', { name: /^Load Event List$/ });
const clear = () => userEvent.click(screen.getByRole('button', { name: /^Clear All$/ }));
async function openBrowse() {
  await waitFor(() => expect(browse()).toBeEnabled());
  await userEvent.click(browse());
}
const notifications = () => useUIStore.getState().notifications;
const count = async (path: string) => (await backend.counts())[path] ?? 0;
const pickerFilters = (index: number) => (openOptions[index] as {
  filters: { name: string; extensions: string[] }[];
}).filters;
async function settled() { await waitFor(() => expect(load()).toBeEnabled()); }
async function finishJobs() {
  await waitFor(async () => expect((await jobApi.listJobs()).data?.every(job => ['completed', 'failed', 'cancelled'].includes(job.status))).toBe(true), { timeout: 20_000 });
}

beforeAll(async () => { await backend.start(); });
beforeEach(async () => {
  localStorage.clear();
  queue.length = 0;
  tickets.length = 0;
  openOptions.length = 0;
  saveOptions.length = 0;
  fileExistsChecks = 0;
  savedPath = null;
  portGate = portEntered = null;
  useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
  useJobStore.setState({ jobs: {}, isConnected: false, connectionError: null, reconnectAttempts: 0 });
  await backend.reset();
  installChooser();
});
afterEach(async () => {
  cleanup();
  for (const ticket of tickets) ticket.gate?.resolve();
  portGate?.resolve();
  portEntered?.resolve();
  await finishJobs();
  Object.defineProperty(window, 'electronAPI', { configurable: true, value: originalElectronApi });
  publishBackendEpoch(null, true);
});
afterAll(async () => { await backend.stop(); });

it('consumes a native import intent once through Strict Mode before remounting', async () => {
  choose(['nicer']);
  mount(<StrictMode><ImportMenuHarness /></StrictMode>);
  await userEvent.click(screen.getByRole('button', { name: 'Native import command' }));
  expect(await screen.findByText(nicerName)).toBeVisible();
  expect(openOptions).toHaveLength(1);
  expect(openOptions[0]).toEqual(expect.objectContaining({ multiple: true }));
  await waitFor(() => expect(screen.getByTestId('navigation-state')).toHaveTextContent('{"preserved":"context"}'));
  await userEvent.click(screen.getByRole('button', { name: 'Toggle ingestion page' }));
  await userEvent.click(screen.getByRole('button', { name: 'Toggle ingestion page' }));
  expect(await screen.findByRole('button', { name: 'Browse Files' })).toBeVisible();
  expect(openOptions).toHaveLength(1);
});

it('discards an older actual file chooser after a newer selection', async () => {
  const older = choose(['rxte'], true);
  choose(['nicer']);
  mount();
  await openBrowse();
  await older.issued;
  await openBrowse();
  expect(await screen.findByText(nicerName)).toBeVisible();
  await settled();
  await act(async () => { older.release(); });
  expect(screen.queryByText(rxteName)).toBeNull();
  expect(await count(sizePath)).toBe(1);
});

it('discards a chooser after clearing the current selection', async () => {
  choose(['rxte']);
  const later = choose(['nicer'], true);
  mount();
  await openBrowse();
  expect(await screen.findByText(rxteName)).toBeVisible();
  await settled();
  await openBrowse();
  await later.issued;
  await clear();
  await act(async () => { later.release(); });
  expect(screen.queryByText(nicerName)).toBeNull();
  expect(screen.queryByText(rxteName)).toBeNull();
});

it('rejects late native authority across a real same-port backend restart', async () => {
  const stale = choose(['rxte'], true);
  mount();
  await openBrowse();
  await stale.issued;
  const port = backend.port();
  await act(async () => { await backend.restart(); stale.release(); });
  expect(backend.port()).toBe(port);
  expect(screen.queryByText(rxteName)).toBeNull();
  expect(await count(sizePath)).toBe(0);
  choose(['nicer']);
  await openBrowse();
  expect(await screen.findByText(nicerName)).toBeVisible();
  await settled();
});

it('does not request metadata or notify when an actual chooser returns after unmount', async () => {
  const abandoned = choose(['rxte'], true);
  const view = mount();
  await openBrowse();
  await abandoned.issued;
  view.unmount();
  await act(async () => { abandoned.release(); });
  expect(await count(sizePath)).toBe(0);
  expect(notifications()).toEqual([]);
});

it('preserves the current measured file size when an old real response arrives', async () => {
  const hold = await backend.hold(sizePath);
  choose(['rxte']);
  choose(['nicer']);
  mount();
  try {
    await openBrowse();
    expect(await hold.received()).toBe(200);
    expect(load()).toBeDisabled();
    await clear();
    await openBrowse();
    const sizes = await backend.sizes();
    const current = `${(sizes.nicer / 1024 ** 2).toFixed(1)} MB`;
    const stale = `${(sizes.rxte / 1024).toFixed(1)} KB`;
    expect(await screen.findByText(current)).toBeVisible();
    await settled();
    await act(async () => { await hold.release(); });
    expect(screen.getByText(current)).toBeVisible();
    expect(screen.queryByText(stale)).toBeNull();
  } finally { await hold.release(); }
});

it('ignores actual metadata from a removed observation', async () => {
  const hold = await backend.hold(metadataPath);
  choose(['rxte']);
  choose(['nicer']);
  mount();
  try {
    await openBrowse();
    await settled();
    await userEvent.click(screen.getByRole('button', { name: 'Advanced Options' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Partial loading' }));
    await userEvent.click(screen.getByRole('button', { name: 'Get File Metadata' }));
    expect(await hold.received()).toBe(200);
    await clear();
    await openBrowse();
    expect(await screen.findByText(nicerName)).toBeVisible();
    await act(async () => { await hold.release(); });
    expect(screen.queryByText('3,518')).toBeNull();
    expect(notifications().some(item => item.title === 'File Metadata')).toBe(false);
  } finally { await hold.release(); }
});

it('does not submit old authority if the actual backend restarts while the port resolves', async () => {
  choose(['rxte']);
  mount();
  await openBrowse();
  await settled();
  const gate = deferred<void>();
  portGate = gate;
  portEntered = deferred<void>();
  await userEvent.click(load());
  await portEntered.promise;
  await act(async () => { await backend.restart(); gate.resolve(); });
  expect(await count(jobPath)).toBe(0);
});

it('does not clear a new selection when an older actual load submission returns', async () => {
  const hold = await backend.hold(jobPath);
  choose(['rxte']);
  choose(['nicer']);
  mount();
  try {
    await openBrowse();
    await settled();
    await userEvent.click(load());
    expect(await hold.received()).toBe(200);
    await clear();
    await openBrowse();
    expect(await screen.findByText(nicerName)).toBeVisible();
    await act(async () => { await hold.release(); });
    expect(screen.getByText(nicerName)).toBeVisible();
    expect(notifications().some(item => item.title === 'Job Submitted')).toBe(false);
    expect(getLastLoadedFiles()).toBeNull();
  } finally { await hold.release(); }
});

it('refreshes real loaded observations on a real job terminal event only once', async () => {
  mount(<LiveJobs><DataIngestionPage /></LiveJobs>);
  await waitFor(() => expect(useJobStore.getState().isConnected).toBe(true));
  expect(await screen.findByText(/No event lists loaded yet/)).toBeVisible();
  const before = await count(listPath);
  const refresh = await backend.hold(listPath);
  try {
    const [file] = await backend.select('rxte');
    const submitted = await jobApi.submitLoadJob({ file_path: file.path, file_grant: file.grant, name: 'm82-loaded', fmt: 'ogip' });
    expect(submitted.success).toBe(true);
    // The local catalogue makes one read on completion. Hold its actual
    // response before the nonempty catalogue can mount any source selectors.
    expect(await refresh.received()).toBe(200);
    expect(await count(listPath)).toBe(before + 1);
    await act(async () => { await refresh.release(); });
    expect(await screen.findByText('m82-loaded', {}, { timeout: 20_000 })).toBeVisible();
    expect(screen.getByText('3,518 events')).toBeVisible();
    const job = useJobStore.getState().jobs[submitted.data!.id];
    expect(job.status).toBe('completed');

    // The new derived event panel uses a separate shared query. Its first
    // read may still be in flight when the catalogue row becomes visible.
    const selector = await screen.findByRole('combobox', { name: 'Source event list' });
    await waitFor(() => expect(selector).not.toHaveAttribute('aria-disabled', 'true'));
    await userEvent.click(selector);
    expect(await screen.findByRole('option', { name: 'm82-loaded (3,518 events)' })).toBeVisible();
    await userEvent.keyboard('{Escape}');
    const after = await count(listPath);
    expect(after).toBe(before + 2);
    await act(async () => {
      useJobStore.getState().upsertJob({ ...job });
      useJobStore.getState().removeJob(job.id);
    });
    expect(await count(listPath)).toBe(after);
  } finally { await refresh.release(); }
});

it('persists actual path hints without storing signed read grants', async () => {
  const [selected] = await backend.select('nicer');
  saveLastLoadedFiles([selected], { [selected.path]: 'nicer' });
  expect(localStorage.getItem('lastLoadedFiles')?.includes(selected.grant)).toBe(false);
  expect(getLastLoadedFiles()).toEqual(expect.objectContaining({ files: [selected.path], fileNames: { [selected.path]: 'nicer' } }));
});

it('replaces stale authority only with a fresh grant from a restarted native session', async () => {
  const original = await backend.select('nicer');
  expect(mergeGrantedSelections(original, []).merged[0].grant === original[0].grant).toBe(true);
  await backend.restart();
  const current = await backend.select('nicer', 'rxte');
  const result = mergeGrantedSelections(original, current);
  expect(result.merged.map(file => file.path)).toEqual(current.map(file => file.path));
  expect(result.merged[0].grant === current[0].grant).toBe(true);
  expect(result.merged[0].grant === original[0].grant).toBe(false);
  expect(result.added.map(file => file.path)).toEqual([current[1].path]);
});

it('shows actual path history as a hint and requires fresh native selection', async () => {
  const [historical] = await backend.select('rxte');
  saveLastLoadedFiles([historical], { [historical.path]: 'history' });
  choose(['nicer']);
  mount();
  expect(await screen.findByText(/Previous path hints \(fresh native selection required\)/)).toHaveTextContent(historical.path);
  await userEvent.click(screen.getByRole('button', { name: 'Reselect Last Files' }));
  expect(openOptions[0]).toEqual(expect.objectContaining({ multiple: true, title: expect.stringContaining('Reselect') }));
  expect((openOptions[0] as { filters: { extensions: string[] }[] }).filters[0].extensions).toContain('gz');
  expect(fileExistsChecks).toBe(0);
  expect(await screen.findByText(nicerName)).toBeVisible();
  await settled();
  expect(await count(sizePath)).toBe(1);
});

it('correlates actual redacted batch sizes by request order when basenames collide', async () => {
  choose(['shared-first', 'shared-second']);
  mount();
  await openBrowse();
  const sizes = await backend.sizes();
  const first = `${(sizes['shared-first'] / 1024 ** 2).toFixed(1)} MB`;
  const second = `${(sizes['shared-second'] / 1024 ** 2).toFixed(1)} MB`;
  const inputs = await screen.findAllByPlaceholderText('Name');
  expect(inputs).toHaveLength(2);
  expect(screen.getByRole('button', { name: 'Remove file 1, shared.fits' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Remove file 2, shared.fits' })).toBeEnabled();
  expect(await within(inputs[0].closest('.MuiListItem-root') as HTMLElement).findByText(first)).toBeVisible();
  expect(await within(inputs[1].closest('.MuiListItem-root') as HTMLElement).findByText(second)).toBeVisible();
});

it('invalidates the real EventList catalogue after deletion and clearing across pages', async () => {
  await backend.seed('rxte', 'nicer');
  const original = (await dataApi.listEventLists()).data ?? [];
  const rxte = original.find(item => item.name === 'rxte');
  const nicer = original.find(item => item.name === 'nicer');
  expect(rxte).toMatchObject({ n_events: 3518, dataset_id: expect.any(String) });
  expect(nicer).toMatchObject({ n_events: 88403, dataset_id: expect.any(String) });
  // Retain the production query cache across route unmounts. The ordinary
  // component-test wrapper immediately discards unobserved queries.
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(<QueryClientProvider client={queryClient}><BackendStatusProvider source={backend.source}>
    <MemoryRouter initialEntries={['/utilities/gti']}>
      <Link to="/data-ingestion">Open Data Ingestion</Link>
      <Link to="/utilities/gti">Open GTI workbench</Link>
      <Routes>
        <Route path="/data-ingestion" element={<DataIngestionPage />} />
        <Route path="/utilities/gti" element={<GTIPage />} />
      </Routes>
    </MemoryRouter>
  </BackendStatusProvider></QueryClientProvider>);
  try {
    const inspect = () => within(screen.getByRole('tabpanel')).getByRole('button', { name: 'Inspect effective GTIs' });
    const selector = () => within(screen.getByRole('tabpanel')).getByRole('combobox', { name: 'Event list to inspect' });
    await screen.findByRole('combobox', { name: 'Event list to inspect' });
    await waitFor(() => expect(selector()).not.toHaveAttribute('aria-disabled', 'true'));
    await userEvent.click(selector());
    await userEvent.click(await screen.findByRole('option', { name: /rxte/ }));
    await userEvent.click(inspect());
    await within(screen.getByRole('tabpanel')).findByRole('table', { name: 'Effective GTIs — exact intervals' });
    expect(await count('/api/utilities/gti/inspect')).toBe(1);
    await userEvent.click(screen.getByRole('link', { name: 'Open Data Ingestion' }));
    const row = (await screen.findByText('rxte', { exact: true })).closest('li') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: 'Delete', exact: true }));
    await waitFor(() => expect(screen.queryByText('rxte', { exact: true })).toBeNull());
    expect(screen.getByText('nicer', { exact: true })).toBeVisible();
    expect((await dataApi.listEventLists()).data).toEqual([nicer]);
    await userEvent.click(screen.getByRole('link', { name: 'Open GTI workbench' }));
    await waitFor(() => expect(inspect()).toBeDisabled());
    expect(selector()).not.toHaveTextContent('rxte');
    await userEvent.click(selector());
    expect(screen.queryByRole('option', { name: /rxte/ })).toBeNull();
    await userEvent.click(await screen.findByRole('option', { name: /nicer/ }));
    expect(inspect()).toBeEnabled();
    expect(await count('/api/utilities/gti/inspect')).toBe(1);
    await userEvent.click(screen.getByRole('link', { name: 'Open Data Ingestion' }));
    await screen.findByText('nicer', { exact: true });
    await userEvent.click(screen.getByRole('button', { name: 'Clear All', exact: true }));
    await screen.findByText(/No event lists loaded yet/);
    expect((await dataApi.listEventLists()).data).toEqual([]);
    await userEvent.click(screen.getByRole('link', { name: 'Open GTI workbench' }));
    await waitFor(() => expect(inspect()).toBeDisabled());
    expect(within(screen.getByRole('tabpanel')).getByText(/No event lists loaded/)).toBeVisible();
  } finally {
    view.unmount();
    queryClient.clear();
  }
});

it('uses actual export capabilities and writes ECSV with a native write grant', async () => {
  await backend.seed('nicer');
  const capabilities = await ioApi.listExportableObjects();
  expect(capabilities.success).toBe(true);
  const hdf5 = capabilities.data?.objects.find(item => item.name === 'nicer')?.formats.includes('hdf5');
  mount();
  const row = (await screen.findByText('nicer')).closest('li');
  expect(row).toHaveTextContent('88,403 events');
  expect(row?.querySelector('p div, span div')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: 'Export to a native-selected destination' }));
  await screen.findByRole('dialog');
  if (hdf5) expect(screen.getByRole('radio', { name: /HDF5/ })).toBeEnabled();
  else {
    expect(screen.getByText(/HDF5 unavailable/)).toBeVisible();
    expect(screen.queryByRole('radio', { name: /HDF5 \(Recommended\)/ })).toBeNull();
  }
  await userEvent.click(screen.getByRole('radio', { name: /ASCII ECSV/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Choose Location' }));
  expect(saveOptions[0]).toEqual({ title: 'Export Event List: nicer', defaultPath: 'nicer.ecsv', filters: [{ name: 'ECSV Files', extensions: ['ecsv'] }] });
  await waitFor(() => expect(savedPath && existsSync(savedPath) && statSync(savedPath).size > 0).toBe(true), { timeout: 20_000 });
  await waitFor(() => expect(notifications().some(item => item.title === 'Data Exported')).toBe(true), { timeout: 20_000 });
  expect(await count('/api/utilities/io/export')).toBe(1);
  expect(await backend.verifyExport()).toBe(88403);
});

it('ignores an older out-of-order real export discovery response', async () => {
  await backend.seed('nicer', 'rxte');
  const first = await backend.hold(exportPath);
  const second = await backend.hold(exportPath);
  mount();
  try {
    const row = (await screen.findByText('nicer')).closest('li') as HTMLElement;
    const other = (await screen.findByText('rxte')).closest('li') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: 'Export to a native-selected destination' }));
    expect(await first.received()).toBe(200);
    await userEvent.click(within(other).getByRole('button', { name: 'Export to a native-selected destination' }));
    expect(await second.received()).toBe(200);
    await act(async () => { await second.release(); });
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/"rxte"/)).toBeVisible();
    await act(async () => { await first.release(); });
    expect(within(dialog).getByText(/"rxte"/)).toBeVisible();
    expect(within(dialog).queryByText(/"nicer"/)).toBeNull();
  } finally { await first.release(); await second.release(); }
});

it('inspects and loads an actual NICER-derived rate FITS table', async () => {
  choose(['scalar']);
  mount(<LightcurveFilePanel />);
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  expect(await screen.findByText(/NICER \/ XTI · HDU 1 RATE · 100 bins/)).toBeVisible();
  expect(screen.getByLabelText('Store as')).toHaveValue('nicer-measured');
  expect(screen.queryByLabelText('Reference epoch MJDREF')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: 'Load light curve' }));
  expect(await screen.findByText(/Loaded light curve 'nicer-measured'/)).toBeVisible();
  const list = await lightcurveApi.listLightcurves();
  expect(list.data?.some(curve => curve.name === 'nicer-measured')).toBe(true);
  const actual = await lightcurveApi.getLightcurveData('nicer-measured', 0);
  const reference = await backend.reference('scalar');
  expect(actual.data?.time).toEqual(reference.time);
  expect(actual.data?.counts).toEqual(reference.counts);
});

it('requires epoch metadata and loads one actual selected NICER energy band', async () => {
  choose(['bands']);
  mount(<LightcurveFilePanel />);
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  const button = await screen.findByRole('button', { name: 'Load light curve' });
  expect(button).toBeDisabled();
  await userEvent.type(screen.getByLabelText('Reference epoch MJDREF'), '56658.00077759259');
  await userEvent.click(screen.getByLabelText('Energy band'));
  await userEvent.click(await screen.findByRole('option', { name: 'Band 2' }));
  await userEvent.click(button);
  expect(await screen.findByText(/Loaded light curve 'nicer-bands'/)).toBeVisible();
  expect((await lightcurveApi.listLightcurves()).data?.some(curve => curve.name === 'nicer-bands')).toBe(true);
  const actual = await lightcurveApi.getLightcurveData('nicer-bands', 0);
  const reference = await backend.reference('bands');
  expect(actual.data?.time).toEqual(reference.time);
  expect(actual.data?.counts).toEqual(reference.counts);
});

it('reports when a genuine mission event FITS file has no rate table', async () => {
  const ticket = choose(['not-curve']);
  mount(<LightcurveFilePanel />);
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  const [choice] = await ticket.issued;
  expect(basename(choice.path)).toBe('event-not-curve.fits');
  expect(await screen.findByText(/no light-curve table/i)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Load light curve' })).toBeNull();
});

it('loads a small actual NICER row selection through the partial-loading controls', async () => {
  choose(['nicer']);
  mount(<LiveJobs><DataIngestionPage /></LiveJobs>);
  await waitFor(() => expect(useJobStore.getState().isConnected).toBe(true));
  await openBrowse();
  await settled();
  const name = 'nicer-selected';
  const input = screen.getByLabelText('Event list name for ' + nicerName);
  await userEvent.clear(input);
  await userEvent.type(input, name);
  await userEvent.click(screen.getByRole('button', { name: 'Advanced Options' }));
  await userEvent.click(screen.getByRole('checkbox', { name: 'Partial loading' }));
  await userEvent.click(screen.getByRole('combobox', { name: 'Loading Mode' }));
  await userEvent.click(screen.getByRole('option', { name: 'Load by Event Count' }));
  const start = screen.getByLabelText('Start Index');
  const quantity = screen.getByLabelText('Event Count');
  await userEvent.clear(start);
  await userEvent.type(start, '1000');
  await userEvent.clear(quantity);
  await userEvent.type(quantity, '128');
  await userEvent.click(load());
  expect(await screen.findByText(name, {}, { timeout: 20_000 })).toBeVisible();
  expect(screen.getByText('128 events')).toBeVisible();
  expect(await backend.verifySlice(name, 1000, 128)).toBe(128);
});

it.skipIf(!largeAvailable)('shows observed size and partial-loading controls for the verified multi-GB NICER FITS file', async () => {
  const initial = statSync(largeSource);
  expect(initial.size).toBe(4_364_369_280);
  choose(['large']);
  mount();
  await openBrowse();
  await screen.findByText(basename(largeSource));
  expect(await screen.findByText(`${(initial.size / 1024 ** 3).toFixed(2)} GB`)).toBeVisible();
  const risk = screen.getByText(/^(SAFE|CAUTION|RISKY|CRITICAL)$/).textContent;
  await screen.findByText(/Would use ~\d+% of available RAM/);
  await userEvent.click(screen.getByRole('button', { name: 'Advanced Options' }));
  const partial = screen.getByRole('checkbox', { name: 'Partial loading' });
  if (risk === 'SAFE') {
    expect(partial).not.toBeChecked();
    await userEvent.click(partial);
  } else expect(partial).toBeChecked();
  await userEvent.click(screen.getByRole('combobox', { name: 'Loading Mode' }));
  await userEvent.click(screen.getByRole('option', { name: 'Load by Event Count' }));
  const start = screen.getByLabelText('Start Index');
  const quantity = screen.getByLabelText('Event Count');
  await userEvent.clear(start);
  await userEvent.type(start, '55950593');
  await userEvent.clear(quantity);
  await userEvent.type(quantity, '0');
  expect(load()).toBeDisabled();
  await userEvent.clear(quantity);
  await userEvent.type(quantity, '131072');
  await settled();
  // The actual 4.36 GB input requires a complete immutable retained snapshot
  // even for a small slice. Its bounded numerical reads are verified separately.
  await clear();
  expect(await count(sizePath)).toBe(1);
  expect(await count(jobPath)).toBe(0);
  expect(await count(metadataPath)).toBe(0);
  const final = statSync(largeSource);
  expect(final.size).toBe(initial.size);
  expect(final.mtimeMs).toBe(initial.mtimeMs);
});

async function exerciseCompressedEvent(codec: 'bz2' | 'xz' | 'zip' | 'Z') {
  const ticket = choose([`nicer-${codec}`]);
  mount(<LiveJobs><DataIngestionPage /></LiveJobs>);
  await waitFor(() => expect(useJobStore.getState().isConnected).toBe(true));
  await openBrowse();
  const [file] = await ticket.issued;
  const filename = basename(file.path);
  expect(filename).toBe(`ni2300020114_0mpu7_cl.evt.${codec}`);
  expect(await screen.findByText(filename)).toBeVisible();
  const compression = ['gz', 'bz2', 'xz', 'zip', 'Z', 'z'];
  const eventExtensions = ['fits', 'fit', 'fts', 'evt'];
  expect(pickerFilters(0)).toEqual(expect.arrayContaining([
    expect.objectContaining({ name: 'FITS / OGIP Event Files', extensions: expect.arrayContaining([
      ...eventExtensions, ...compression,
      ...compression.flatMap(suffix => eventExtensions.map(base => `${base}.${suffix}`)),
    ]) }),
    expect.objectContaining({ name: 'HDF5 Event Files', extensions: ['hdf5', 'h5'] }),
    expect.objectContaining({ name: 'ECSV Event Files', extensions: ['ecsv'] }),
  ]));
  await settled();
  const name = `nicer-${codec}-loaded`;
  const input = screen.getByLabelText('Event list name for ' + filename);
  await userEvent.clear(input);
  await userEvent.type(input, name);
  await userEvent.click(load());
  expect(await screen.findByText(name, {}, { timeout: 20_000 })).toBeVisible();
  expect(screen.getByText('88,403 events')).toBeVisible();
  expect(await backend.verifySlice(name, 0, 88403)).toBe(88403);
}

it.each(['bz2', 'xz', 'zip'] as const)(
  'opens a genuine NICER .evt.%s through the compressed event filters', exerciseCompressedEvent, 60_000,
);

it('opens a genuine NICER .evt.Z through the UNIX compress event filter', async context => {
  if (!await backend.supportsLzw()) context.skip('The optional UNIX compress encoder or decoder is unavailable');
  await exerciseCompressedEvent('Z');
}, 60_000);

async function exerciseCompressedResponse(codec: 'gz' | 'bz2' | 'xz' | 'Z') {
  const eventTicket = choose(['nustar-det3']);
  const responseTicket = choose([`response-${codec}`]);
  mount(<LiveJobs><DataIngestionPage /></LiveJobs>);
  await waitFor(() => expect(useJobStore.getState().isConnected).toBe(true));
  await openBrowse();
  const [events] = await eventTicket.issued;
  await settled();
  const name = `nustar-det3-${codec}`;
  const input = screen.getByLabelText('Event list name for ' + basename(events.path));
  await userEvent.clear(input);
  await userEvent.type(input, name);
  await userEvent.click(screen.getByRole('button', { name: 'Advanced Options' }));
  await userEvent.click(screen.getByRole('button', { name: /^Browse$/ }));
  const [response] = await responseTicket.issued;
  expect(basename(response.path)).toBe(`nuAdet3_20100101v002.rmf.${codec}`);
  const compression = ['gz', 'bz2', 'xz', 'Z', 'z'];
  const filters = pickerFilters(1);
  expect(filters).toEqual(expect.arrayContaining([
    expect.objectContaining({ name: 'Response Matrix Files', extensions: expect.arrayContaining([
      'rmf', 'rsp', ...compression,
      ...compression.flatMap(suffix => ['rmf', 'rsp'].map(base => `${base}.${suffix}`)),
    ]) }),
    expect.objectContaining({ name: 'FITS Files', extensions: expect.arrayContaining([
      'fits', 'fit', ...compression,
      ...compression.flatMap(suffix => ['fits', 'fit'].map(base => `${base}.${suffix}`)),
    ]) }),
  ]));
  expect(filters.flatMap(filter => filter.extensions).some(extension => extension.endsWith('zip'))).toBe(false);
  await waitFor(() => expect(screen.getByPlaceholderText('Optional: Path to RMF file')).toHaveValue(response.path));
  await userEvent.click(load());
  expect(await screen.findByText(name, {}, { timeout: 25_000 })).toBeVisible();
  expect(screen.getByText('7,282 events')).toBeVisible();
  expect(await backend.verifyCalibratedResponse(name)).toBe(7282);
}

it.skipIf(!nustarAvailable).each(['gz', 'bz2', 'xz'] as const)(
  'selects a genuine NuSTAR response .rmf.%s and calibrates the actual detector event list',
  exerciseCompressedResponse, 60_000,
);

it.skipIf(!nustarAvailable)('selects a genuine NuSTAR response .rmf.Z through the UNIX compress filter', async context => {
  if (!await backend.supportsLzw()) context.skip('The optional UNIX compress encoder or decoder is unavailable');
  await exerciseCompressedResponse('Z');
}, 60_000);
