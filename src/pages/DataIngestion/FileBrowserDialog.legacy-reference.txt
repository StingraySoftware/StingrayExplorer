import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { renderWithProviders } from '@/test/testUtils';

const listObservationFiles = vi.fn();
const downloadToDiskSSE = vi.fn();
const addNotification = vi.fn();

vi.mock('@/api/archiveApi', () => ({
  archiveApi: {
    listObservationFiles: (...args: unknown[]) => listObservationFiles(...args),
    downloadToDiskSSE: (...args: unknown[]) => downloadToDiskSSE(...args),
  },
}));

vi.mock('@/store/uiStore', () => ({
  useUIStore: () => ({ addNotification }),
}));

import FileBrowserDialog from './FileBrowserDialog';

// The remaining simulated adverse IPC and terminal-receipt scenarios retain
// the measured NICER catalog entry and independently verified download receipt.
// Real native chooser, archive API, selection and cancellation qualification
// lives in the HEASARC integration and native Linux acceptance checks.
const FILE_NAME = 'ni2300020114_0mpu7_cl.evt.gz';
const BASE_URL = 'https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/';
const FILE_URL = `${BASE_URL}xti/event_cl/${FILE_NAME}`;
const RECEIPT = {
  type: 'complete', file_name: FILE_NAME, size_bytes: 2032317,
  sha256: 'e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961', warnings: [],
};
const DESTINATION = `/verified/${FILE_NAME}`;
const GRANT_MARKER = 'public-qualification-marker';
const OBS_DATA = { ra: 49.8399, dec: 3.369774 };
const FILE_TREE = {
  success: true,
  data: {
    base_url: BASE_URL,
    mission: 'NICER',
    obsid: '2300020114',
    total_files: 1,
    files: [
      {
        path: FILE_NAME,
        name: FILE_NAME,
        is_directory: false,
        file_type: 'event',
        size_bytes: 1992294,
        size_display: '1.9 MB',
        full_url: FILE_URL,
      },
    ],
  },
  message: 'Found one file',
  error: null,
};

function renderDialog(onDownloadComplete = vi.fn()) {
  renderWithProviders(
    <FileBrowserDialog
      open
      onClose={vi.fn()}
      mission="NICER"
      obsid="2300020114"
      obsTime="58827.7332407407"
      targetName="kap01_Cet"
      obsData={OBS_DATA}
      onDownloadComplete={onDownloadComplete}
    />
  );
  return onDownloadComplete;
}

describe('FileBrowserDialog secure archive download', () => {
  const saveGrantedFile = vi.fn();
  const rawSaveFile = vi.fn();
  const rawShowItemInFolder = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    listObservationFiles.mockResolvedValue(FILE_TREE);
    saveGrantedFile.mockResolvedValue({
      path: DESTINATION,
      grant: GRANT_MARKER,
    });
    Object.defineProperty(window, 'electronAPI', {
      configurable: true,
      value: {
        saveGrantedFile,
        saveFile: rawSaveFile,
        showItemInFolder: rawShowItemInFolder,
      },
    });
  });

  it('keeps a confirmed measured completion when an extra adverse terminal event follows it', async () => {
    downloadToDiskSSE.mockImplementation(async function* () {
      yield {
        type: 'progress',
        bytes_downloaded: RECEIPT.size_bytes,
        total_bytes: RECEIPT.size_bytes,
        percent: 100,
      };
      yield RECEIPT;
      yield { type: 'error', error: 'must not replace confirmed completion' };
    });
    const onDownloadComplete = renderDialog();

    expect(await screen.findByText(FILE_NAME)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Download' }));

    await waitFor(() => {
      expect(downloadToDiskSSE).toHaveBeenCalledTimes(1);
    });
    expect(saveGrantedFile).toHaveBeenCalledWith({
      title: 'Save Downloaded File',
      defaultPath: FILE_NAME,
      filters: [
        { name: 'FITS Files', extensions: ['fits', 'fits.gz', 'evt', 'evt.gz'] },
        { name: 'All Files', extensions: ['*'] },
      ],
    });
    expect(downloadToDiskSSE).toHaveBeenCalledWith(
      expect.objectContaining({
        url: FILE_TREE.data.files[0].full_url,
        destination_path: DESTINATION,
        destination_grant: GRANT_MARKER,
        signal: expect.any(AbortSignal),
      })
    );
    expect(await screen.findByText(`Downloaded ${FILE_NAME} (1.9 MB)`)).toBeInTheDocument();
    expect(screen.queryByText(DESTINATION)).not.toBeInTheDocument();
    expect(screen.queryByText(GRANT_MARKER)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Show in Folder' })).not.toBeInTheDocument();
    expect(rawSaveFile).not.toHaveBeenCalled();
    expect(rawShowItemInFolder).not.toHaveBeenCalled();
    expect(onDownloadComplete).toHaveBeenCalledWith();
    expect(screen.queryByText('must not replace confirmed completion')).not.toBeInTheDocument();
  });

  it('reports native grant issuance failure without starting a download', async () => {
    saveGrantedFile.mockRejectedValue(
      new Error('sensitive backend failure at /private/destination')
    );
    renderDialog();

    expect(await screen.findByText(FILE_NAME)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Download' }));

    await waitFor(() => {
      expect(addNotification).toHaveBeenCalledWith({
        type: 'error',
        title: 'Secure Save Failed',
        message: 'Could not authorize the selected destination. Please try again.',
      });
    });
    expect(downloadToDiskSSE).not.toHaveBeenCalled();
    expect(screen.queryByText('/private/destination')).not.toBeInTheDocument();
  });

  it('reports cancellation and invokes the completion callback on a successful same-dialog retry', async () => {
    let observedSignal: AbortSignal | undefined;
    downloadToDiskSSE.mockImplementation(async function* (params: {
      signal: AbortSignal;
    }) {
      observedSignal = params.signal;
      yield {
        type: 'progress',
        bytes_downloaded: 262144,
        total_bytes: RECEIPT.size_bytes,
        percent: 12.9,
      };
      await new Promise<void>((_resolve, reject) => {
        params.signal.addEventListener(
          'abort',
          () => reject(new DOMException('aborted', 'AbortError')),
          { once: true }
        );
      });
    });
    const onDownloadComplete = renderDialog();

    expect(await screen.findByText(FILE_NAME)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Download' }));
    expect(await screen.findByRole('button', { name: 'Cancel Download' })).toBeEnabled();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel Download' }));

    expect(observedSignal?.aborted).toBe(true);
    expect(await screen.findByText(/Cancellation requested.*Check the destination before retrying/)).toBeInTheDocument();
    expect(onDownloadComplete).not.toHaveBeenCalled();
    expect(addNotification).toHaveBeenCalledWith(
      expect.objectContaining({
        type: 'warning', title: 'Cancellation requested',
        message: expect.stringContaining('The file may already have been saved.'),
      })
    );
    expect(rawSaveFile).not.toHaveBeenCalled();
    expect(rawShowItemInFolder).not.toHaveBeenCalled();
    downloadToDiskSSE.mockImplementationOnce(async function* () {
      yield RECEIPT;
    });
    await userEvent.click(screen.getByRole('button', { name: 'Download' }));
    await waitFor(() => expect(onDownloadComplete).toHaveBeenCalledOnce());
    expect(saveGrantedFile).toHaveBeenCalledTimes(2);
  });
});
