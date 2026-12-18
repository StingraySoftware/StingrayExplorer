import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { StrictMode, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';
import DataIngestionPage, {
  detectFormatFromExtension,
  getLastLoadedFiles,
  mergeGrantedSelections,
  saveLastLoadedFiles,
  validateRemoteSourceUrl,
} from './index';
import { renderWithProviders } from '@/test/testUtils';
import { publishBackendEpoch } from '@/api/backendEpoch';

const mocks = vi.hoisted(() => ({
  addNotification: vi.fn(),
  getPort: vi.fn().mockResolvedValue(8765),
  listEventLists: vi.fn(),
  checkFileSize: vi.fn(),
  checkBatchFileSize: vi.fn(),
  getFileMetadata: vi.fn(),
  submitLoadJob: vi.fn(),
  submitBatchJob: vi.fn(),
  listExportableObjects: vi.fn(),
  exportObject: vi.fn(),
  jobStoreListeners: new Set<(state: unknown, previous: unknown) => void>(),
}));

vi.mock('@/api/client', () => ({ apiClient: { getPort: mocks.getPort } }));
vi.mock('@/api/dataApi', () => ({
  dataApi: {
    listEventLists: mocks.listEventLists,
    checkFileSize: mocks.checkFileSize,
    checkBatchFileSize: mocks.checkBatchFileSize,
    getFileMetadata: mocks.getFileMetadata,
  },
}));
vi.mock('@/api/jobApi', () => ({ jobApi: {
  submitLoadJob: mocks.submitLoadJob, submitBatchJob: mocks.submitBatchJob,
} }));
vi.mock('@/api/ioApi', () => ({
  ioApi: {
    listExportableObjects: mocks.listExportableObjects,
    exportObject: mocks.exportObject,
  },
}));
vi.mock('@/store/uiStore', () => ({
  useUIStore: () => ({ addNotification: mocks.addNotification }),
}));
vi.mock('@/store/jobStore', () => ({
  useJobStore: Object.assign(() => ({ jobs: {} }), {
    subscribe: (listener: (state: unknown, previous: unknown) => void) => {
      mocks.jobStoreListeners.add(listener);
      return () => { mocks.jobStoreListeners.delete(listener); };
    },
  }),
}));
vi.mock('./HeasarcBrowserPanel', () => ({ default: () => null }));

const exportCapabilityResponse = (...names: string[]) => ({
  success: true,
  data: {
    objects: names.map((name) => ({
      object_type: 'event_list',
      name,
      row_count: 2,
      exportable: true,
      formats: ['ecsv'],
      reason: null,
    })),
    capability_matrix: {
      event_list: {
        ecsv: { supported: true, notes: 'Verified ECSV' },
        hdf5: { supported: false, notes: 'h5py is not installed' },
      },
    },
    format_allowlist: ['ecsv'],
    excluded_formats: { hdf5: 'h5py is not installed' },
  },
  message: '',
  error: null,
});

function deferred<T>(): {
  promise: Promise<T>;
  resolve: (value: T) => void;
} {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

function ImportMenuHarness() {
  const navigate = useNavigate();
  const location = useLocation();
  const [visible, setVisible] = useState(true);
  return <>
    <button onClick={() => void navigate('/data-ingestion', {
      state: { nativeImportRequest: 'native-import-1', preserved: 'context' },
    })}>Native import command</button>
    <button onClick={() => setVisible((value) => !value)}>Toggle ingestion page</button>
    <output data-testid="navigation-state">{JSON.stringify(location.state)}</output>
    {visible ? <DataIngestionPage /> : null}
  </>;
}

const selectedFile = (name: string) => ({ path: `/science/${name}.fits`, grant: `${name}-grant` });
const fileSize = (size: number) => ({
  success: true, message: '', error: null,
  data: {
    file_size_bytes: size * 1024 * 1024, file_size_mb: size, file_size_gb: size / 1024,
    risk_level: 'safe', recommend_lazy: false,
  },
});

describe('Data Ingestion granted selections', () => {
  const originalElectronApi = window.electronAPI;
  const storage = new Map<string, string>();
  const localStorageMock = {
    clear: () => storage.clear(),
    getItem: (key: string) => storage.get(key) ?? null,
    key: (index: number) => [...storage.keys()][index] ?? null,
    get length() {
      return storage.size;
    },
    removeItem: (key: string) => {
      storage.delete(key);
    },
    setItem: (key: string, value: string) => {
      storage.set(key, value);
    },
  } satisfies Storage;

  beforeEach(() => {
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      value: localStorageMock,
    });
    localStorage.clear();
    publishBackendEpoch(null, true);
    vi.clearAllMocks();
    mocks.getPort.mockResolvedValue(8765);
    mocks.listEventLists.mockResolvedValue({
      success: true,
      data: [],
      message: '',
      error: null,
    });
    mocks.checkFileSize.mockResolvedValue({
      success: false,
      data: null,
      message: 'not needed in this UI test',
      error: null,
    });
    mocks.checkBatchFileSize.mockResolvedValue({
      success: false,
      data: null,
      message: 'not needed in this UI test',
      error: null,
    });
    mocks.getFileMetadata.mockReset();
    mocks.submitLoadJob.mockReset();
    mocks.submitBatchJob.mockReset();
    mocks.listExportableObjects.mockReset();
    mocks.exportObject.mockResolvedValue({
      success: true,
      data: { verified: true },
      message: 'Exported',
      error: null,
    });
  });

  afterEach(() => {
    publishBackendEpoch(null, true);
    Object.defineProperty(window, 'electronAPI', {
      configurable: true,
      value: originalElectronApi,
    });
  });

  it('consumes a native import intent once through Strict Mode and removes it before remounting', async () => {
    const openGrantedFile = vi.fn().mockResolvedValue([selectedFile('native')]);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    renderWithProviders(<StrictMode><ImportMenuHarness /></StrictMode>);

    await userEvent.click(screen.getByRole('button', { name: 'Native import command' }));
    expect(await screen.findByText('native.fits')).toBeInTheDocument();
    expect(openGrantedFile).toHaveBeenCalledTimes(1);
    expect(openGrantedFile).toHaveBeenCalledWith(expect.objectContaining({ multiple: true }));
    await waitFor(() => expect(screen.getByTestId('navigation-state')).toHaveTextContent('{"preserved":"context"}'));
    await userEvent.click(screen.getByRole('button', { name: 'Toggle ingestion page' }));
    await userEvent.click(screen.getByRole('button', { name: 'Toggle ingestion page' }));
    expect(await screen.findByRole('button', { name: 'Browse Files' })).toBeInTheDocument();
    expect(openGrantedFile).toHaveBeenCalledTimes(1);
  });

  it('ignores an older file dialog after a newer dialog selects different files', async () => {
    const older = deferred<ReturnType<typeof selectedFile>[]>();
    const openGrantedFile = vi.fn().mockReturnValueOnce(older.promise)
      .mockResolvedValueOnce([selectedFile('newer')]);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    renderWithProviders(<DataIngestionPage />);
    const browse = screen.getByRole('button', { name: 'Browse Files' });
    await userEvent.click(browse);
    await userEvent.click(browse);
    expect(await screen.findByText('newer.fits')).toBeInTheDocument();
    await act(async () => { older.resolve([selectedFile('older')]); await older.promise; });
    expect(screen.queryByText('older.fits')).not.toBeInTheDocument();
    expect(mocks.checkFileSize).toHaveBeenCalledTimes(1);
    expect(mocks.checkFileSize).toHaveBeenCalledWith({ file_path: '/science/newer.fits', file_grant: 'newer-grant' });
  });

  it('ignores a dialog that completes after the current selection was cleared', async () => {
    const pending = deferred<ReturnType<typeof selectedFile>[]>();
    const openGrantedFile = vi.fn().mockResolvedValueOnce([selectedFile('initial')])
      .mockReturnValueOnce(pending.promise);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    expect(await screen.findByText('initial.fits')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    await userEvent.click(screen.getByRole('button', { name: /^Clear All$/ }));
    await act(async () => { pending.resolve([selectedFile('cleared')]); await pending.promise; });
    expect(screen.queryByText('cleared.fits')).not.toBeInTheDocument();
    expect(screen.queryByText('initial.fits')).not.toBeInTheDocument();
  });

  it('rejects late native authority across a same-port backend restart', async () => {
    publishBackendEpoch(1, true);
    const pending = deferred<ReturnType<typeof selectedFile>[]>();
    const openGrantedFile = vi.fn().mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce([selectedFile('fresh')]);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    publishBackendEpoch(2, false);
    publishBackendEpoch(2, true);
    await act(async () => { pending.resolve([selectedFile('stale')]); await pending.promise; });
    expect(screen.queryByText('stale.fits')).not.toBeInTheDocument();
    expect(mocks.checkFileSize).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    expect(await screen.findByText('fresh.fits')).toBeInTheDocument();
  });

  it('does not fetch metadata or notify when a native dialog completes after unmount', async () => {
    const pending = deferred<ReturnType<typeof selectedFile>[]>();
    const openGrantedFile = vi.fn().mockReturnValue(pending.promise);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    const { unmount } = renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    unmount();
    await act(async () => { pending.resolve([selectedFile('abandoned')]); await pending.promise; });
    expect(mocks.checkFileSize).not.toHaveBeenCalled();
    expect(mocks.addNotification).not.toHaveBeenCalled();
  });

  it('keeps size information for the current selection when an old response arrives late', async () => {
    const pending = deferred<ReturnType<typeof fileSize>>();
    const openGrantedFile = vi.fn().mockResolvedValueOnce([selectedFile('old')])
      .mockResolvedValueOnce([selectedFile('current')]);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    mocks.checkFileSize.mockReturnValueOnce(pending.promise).mockResolvedValueOnce(fileSize(12));
    renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    await waitFor(() => expect(mocks.checkFileSize).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('button', { name: 'Load Event List' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: /^Clear All$/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    expect(await screen.findByText('12.0 MB')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Load Event List' })).toBeEnabled();
    await act(async () => { pending.resolve(fileSize(991)); await pending.promise; });
    expect(screen.getByText('12.0 MB')).toBeInTheDocument();
    expect(screen.queryByText('991.0 MB')).not.toBeInTheDocument();
  });

  it('ignores metadata from a removed file instead of changing the new file loading settings', async () => {
    const pending = deferred<{ success: boolean; message: string; error: null; data: object }>();
    const openGrantedFile = vi.fn().mockResolvedValueOnce([selectedFile('old')])
      .mockResolvedValueOnce([selectedFile('current')]);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    mocks.getFileMetadata.mockReturnValueOnce(pending.promise);
    renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    await userEvent.click(screen.getByRole('button', { name: 'Advanced Options' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Partial loading' }));
    await userEvent.click(screen.getByRole('button', { name: 'Get File Metadata' }));
    await waitFor(() => expect(mocks.getFileMetadata).toHaveBeenCalledTimes(1));
    await userEvent.click(screen.getByRole('button', { name: /^Clear All$/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    await act(async () => {
      pending.resolve({ success: true, message: '', error: null, data: {
        total_events: 999999, duration: 9000, time_range: [0, 9000],
        recommended_loading: { suggested_chunk_size: 99999 },
      } });
      await pending.promise;
    });
    expect(await screen.findByText('current.fits')).toBeInTheDocument();
    expect(screen.queryByText('999,999')).not.toBeInTheDocument();
    expect(mocks.addNotification).not.toHaveBeenCalledWith(expect.objectContaining({ title: 'File Metadata' }));
  });

  it('does not submit a stale file grant when the backend changes while its port is being resolved', async () => {
    publishBackendEpoch(1, true);
    const openGrantedFile = vi.fn().mockResolvedValue([selectedFile('selected')]);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    await waitFor(() => expect(mocks.checkFileSize).toHaveBeenCalledTimes(1));
    const pendingPort = deferred<number>();
    mocks.getPort.mockReturnValue(pendingPort.promise);
    await userEvent.click(screen.getByRole('button', { name: /^Load Event List$/ }));
    publishBackendEpoch(2, false);
    publishBackendEpoch(2, true);
    await act(async () => { pendingPort.resolve(8765); await pendingPort.promise; });
    expect(mocks.submitLoadJob).not.toHaveBeenCalled();
  });

  it('does not clear newer file selections when an older load submission completes', async () => {
    const openGrantedFile = vi.fn().mockResolvedValueOnce([selectedFile('submitted')])
      .mockResolvedValueOnce([selectedFile('new-selection')]);
    const pendingJob = deferred<{ success: boolean; data: { display_name: string }; message: string; error: null }>();
    mocks.submitLoadJob.mockReturnValue(pendingJob.promise);
    Object.defineProperty(window, 'electronAPI', { configurable: true, value: { openGrantedFile } });
    renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    await userEvent.click(screen.getByRole('button', { name: /^Load Event List$/ }));
    await waitFor(() => expect(mocks.submitLoadJob).toHaveBeenCalledTimes(1));
    await userEvent.click(screen.getByRole('button', { name: /^Clear All$/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));
    expect(await screen.findByText('new-selection.fits')).toBeInTheDocument();
    await act(async () => {
      pendingJob.resolve({ success: true, data: { display_name: 'submitted' }, message: '', error: null });
      await pendingJob.promise;
    });
    expect(screen.getByText('new-selection.fits')).toBeInTheDocument();
    expect(mocks.addNotification).not.toHaveBeenCalledWith(expect.objectContaining({ title: 'Job Submitted' }));
    expect(getLastLoadedFiles()).toBeNull();
  });

  it('refreshes loaded event lists when a load job completes', async () => {
    renderWithProviders(<DataIngestionPage />);
    await waitFor(() => expect(mocks.listEventLists).toHaveBeenCalledTimes(1));

    const previous = { jobs: {} };
    act(() => {
      for (const listener of mocks.jobStoreListeners) {
        listener({ jobs: { a: { status: 'running', type: 'load_event_list' } } }, previous);
      }
    });
    await act(async () => {});
    expect(mocks.listEventLists).toHaveBeenCalledTimes(1);

    act(() => {
      for (const listener of mocks.jobStoreListeners) {
        listener({ jobs: { a: { status: 'completed', type: 'load_event_list' } } }, previous);
      }
    });
    await waitFor(() => expect(mocks.listEventLists).toHaveBeenCalledTimes(2));
    const completed = { status: 'completed', type: 'load_event_list' };
    const history = { jobs: { a: completed } };
    act(() => {
      for (const listener of mocks.jobStoreListeners) {
        listener({ jobs: { a: completed, b: { status: 'running', type: 'analysis' } } }, history);
        listener({ jobs: { a: { ...completed } } }, history);
        listener({ jobs: {} }, history);
      }
    });
    await act(async () => {});
    expect(mocks.listEventLists).toHaveBeenCalledTimes(2);
  });

  it('persists historical path hints without persisting grants', () => {
    saveLastLoadedFiles(
      [{ path: '/science/events.fits', grant: 'never-persist-this' }],
      { '/science/events.fits': 'events' }
    );

    const serialized = localStorage.getItem('lastLoadedFiles');
    expect(serialized).not.toContain('never-persist-this');
    expect(getLastLoadedFiles()).toEqual(
      expect.objectContaining({
        files: ['/science/events.fits'],
        fileNames: { '/science/events.fits': 'events' },
      })
    );
  });

  it('replaces stale authority only with a freshly selected grant', () => {
    const current = [{ path: '/science/events.fits', grant: 'stale-grant' }];
    expect(mergeGrantedSelections(current, [])).toEqual({ merged: current, added: [] });
    expect(
      mergeGrantedSelections(current, [
        { path: '/science/events.fits', grant: 'fresh-grant' },
        { path: '/science/second.hdf5', grant: 'second-grant' },
      ])
    ).toEqual({
      merged: [
        { path: '/science/events.fits', grant: 'fresh-grant' },
        { path: '/science/second.hdf5', grant: 'second-grant' },
      ],
      added: [{ path: '/science/second.hdf5', grant: 'second-grant' }],
    });
  });

  it('shows history as a hint and requires a fresh native granted selection', async () => {
    localStorage.setItem(
      'lastLoadedFiles',
      JSON.stringify({
        files: ['/historical/events.fits'],
        fileNames: { '/historical/events.fits': 'historical-events' },
        timestamp: Date.now(),
      })
    );
    const openGrantedFile = vi.fn().mockResolvedValue([
      { path: '/fresh/events.fits', grant: 'fresh-grant' },
    ]);
    const fileExists = vi.fn();
    Object.defineProperty(window, 'electronAPI', {
      configurable: true,
      value: { openGrantedFile, fileExists },
    });

    renderWithProviders(<DataIngestionPage />);

    expect(
      await screen.findByText(/Previous path hints \(fresh native selection required\)/)
    ).toHaveTextContent('/historical/events.fits');
    await userEvent.click(screen.getByRole('button', { name: 'Reselect Last Files' }));

    expect(openGrantedFile).toHaveBeenCalledWith(
      expect.objectContaining({ multiple: true, title: expect.stringContaining('Reselect') })
    );
    expect(openGrantedFile.mock.calls[0][0].filters[0].extensions).toContain('gz');
    expect(fileExists).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(mocks.checkFileSize).toHaveBeenCalledWith({
        file_path: '/fresh/events.fits',
        file_grant: 'fresh-grant',
      })
    );
    expect(await screen.findByText('events.fits')).toBeInTheDocument();
  });

  it('correlates redacted batch-size entries by request order when basenames collide', async () => {
    const openGrantedFile = vi.fn().mockResolvedValue([
      { path: '/first/shared.fits', grant: 'first-grant' },
      { path: '/second/shared.fits', grant: 'second-grant' },
    ]);
    Object.defineProperty(window, 'electronAPI', {
      configurable: true,
      value: { openGrantedFile },
    });
    mocks.checkBatchFileSize.mockResolvedValue({
      success: true,
      data: {
        files: [
          {
            file_name: 'shared.fits',
            size_mb: 11,
            estimated_ram_mb: 22,
            ram_percent: 10,
            risk_level: 'safe',
          },
          {
            file_name: 'shared.fits',
            size_mb: 33,
            estimated_ram_mb: 66,
            ram_percent: 20,
            risk_level: 'safe',
          },
        ],
        total: {
          size_mb: 44,
          estimated_ram_mb: 88,
          ram_percent: 30,
          risk_level: 'safe',
        },
        available_ram_mb: 1024,
        file_count: 2,
        recommend_partial_loading: false,
      },
      message: '',
      error: null,
    });

    renderWithProviders(<DataIngestionPage />);
    await userEvent.click(screen.getByRole('button', { name: 'Browse Files' }));

    await waitFor(() =>
      expect(mocks.checkBatchFileSize).toHaveBeenCalledWith([
        { file_path: '/first/shared.fits', file_grant: 'first-grant' },
        { file_path: '/second/shared.fits', file_grant: 'second-grant' },
      ])
    );
    const nameInputs = await screen.findAllByPlaceholderText('Name');
    const firstRow = nameInputs[0].closest('.MuiListItem-root');
    const secondRow = nameInputs[1].closest('.MuiListItem-root');
    expect(firstRow).not.toBeNull();
    expect(secondRow).not.toBeNull();
    expect(screen.getByRole('button', { name: 'Remove file 1, shared.fits' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Remove file 2, shared.fits' })).toBeEnabled();
    expect(within(firstRow as HTMLElement).getByText('11.0 MB')).toBeInTheDocument();
    expect(within(secondRow as HTMLElement).getByText('33.0 MB')).toBeInTheDocument();
  });

  it('does not recognize pickle as an allowed input format', () => {
    expect(detectFormatFromExtension('/science/events.pkl')).toBe('ogip');
    expect(detectFormatFromExtension('/science/events.ecsv')).toBe('ascii.ecsv');
  });

  it('rejects non-HTTPS remote sources before submission', () => {
    expect(validateRemoteSourceUrl('https://example.test/events.fits')).toBeNull();
    expect(validateRemoteSourceUrl('http://example.test/events.fits')).toBe(
      'Only HTTPS URLs are supported for remote event files.'
    );
    expect(validateRemoteSourceUrl('ftp://example.test/events.fits')).toBe(
      'Only HTTPS URLs are supported for remote event files.'
    );
  });

  it('hides unavailable HDF5 and exports ECSV with an exact native write grant', async () => {
    mocks.listEventLists.mockResolvedValue({
      success: true,
      data: [
        {
          name: 'events',
          n_events: 2,
          time_range: [0, 1],
        },
      ],
      message: '',
      error: null,
    });
    mocks.listExportableObjects.mockResolvedValue({
      success: true,
      data: {
        objects: [
          {
            object_type: 'event_list',
            name: 'events',
            row_count: 2,
            exportable: true,
            formats: ['ecsv'],
            reason: null,
          },
        ],
        capability_matrix: {
          event_list: {
            ecsv: { supported: true, notes: 'Verified ECSV' },
            hdf5: { supported: false, notes: 'h5py is not installed' },
          },
        },
        format_allowlist: ['ecsv'],
        excluded_formats: { hdf5: 'h5py is not installed' },
      },
      message: '',
      error: null,
    });
    const saveGrantedFile = vi.fn().mockResolvedValue({
      path: '/exports/events.ecsv',
      grant: 'write-grant',
    });
    Object.defineProperty(window, 'electronAPI', {
      configurable: true,
      value: { saveGrantedFile },
    });

    renderWithProviders(<DataIngestionPage />);

    expect(await screen.findByText('events')).toBeInTheDocument();
    const row = screen.getByText('events').closest('li');
    expect(row).toHaveTextContent('2 events');
    expect(row?.querySelector('p div, span div')).toBeNull();
    await userEvent.click(
      screen.getByRole('button', { name: 'Export to a native-selected destination' })
    );

    expect(await screen.findByText('HDF5 unavailable: h5py is not installed')).toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: /HDF5 \(Recommended\)/ })).not.toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /ASCII ECSV/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Choose Location' }));

    expect(saveGrantedFile).toHaveBeenCalledWith({
      title: 'Export Event List: events',
      defaultPath: 'events.ecsv',
      filters: [{ name: 'ECSV Files', extensions: ['ecsv'] }],
    });
    expect(mocks.exportObject).toHaveBeenCalledWith({
      object_type: 'event_list',
      object_name: 'events',
      format: 'ecsv',
      destination_path: '/exports/events.ecsv',
      destination_grant: 'write-grant',
    });
  });

  it('ignores an older export discovery response that completes out of order', async () => {
    mocks.listEventLists.mockResolvedValue({
      success: true,
      data: [
        { name: 'first-events', n_events: 2, time_range: [0, 1] },
        { name: 'second-events', n_events: 2, time_range: [0, 1] },
      ],
      message: '',
      error: null,
    });
    const firstRequest = deferred<ReturnType<typeof exportCapabilityResponse>>();
    const secondRequest = deferred<ReturnType<typeof exportCapabilityResponse>>();
    mocks.listExportableObjects
      .mockImplementationOnce(() => firstRequest.promise)
      .mockImplementationOnce(() => secondRequest.promise);

    renderWithProviders(<DataIngestionPage />);

    expect(await screen.findByText('first-events')).toBeInTheDocument();
    const exportButtons = screen.getAllByRole('button', {
      name: 'Export to a native-selected destination',
    });
    await userEvent.click(exportButtons[0]);
    await userEvent.click(exportButtons[1]);
    expect(mocks.listExportableObjects).toHaveBeenCalledTimes(2);

    await act(async () => {
      secondRequest.resolve(exportCapabilityResponse('first-events', 'second-events'));
      await secondRequest.promise;
    });
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/"second-events"/)).toBeInTheDocument();

    await act(async () => {
      firstRequest.resolve(exportCapabilityResponse('first-events', 'second-events'));
      await firstRequest.promise;
    });
    expect(within(dialog).getByText(/"second-events"/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/"first-events"/)).not.toBeInTheDocument();
  });
});
