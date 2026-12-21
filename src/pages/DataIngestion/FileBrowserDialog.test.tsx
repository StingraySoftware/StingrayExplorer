import { createHash } from 'node:crypto';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { archiveApi, type DownloadToDiskCompleteEvent, type DownloadToDiskEvent } from '@/api/archiveApi';
import { apiClient } from '@/api/client';
import { useUIStore } from '@/store/uiStore';
import { renderWithProviders } from '@/test/testUtils';
import FileBrowserDialog from './FileBrowserDialog';

const fileName = 'ni2300020114_0mpu7_cl.evt.gz';
const baseUrl = 'https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/';
const fileUrl = `${baseUrl}xti/event_cl/${fileName}`;

// Original measured NICER product and its independently verified HEASARC
// download receipt. Only the exceptional local event delivery and native
// chooser boundary are controlled here; the SSE parser and dialog are real.
const receipt: DownloadToDiskCompleteEvent = {
  type: 'complete',
  file_name: fileName,
  size_bytes: 2032317,
  sha256: 'e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961',
  warnings: [],
};

describe('FileBrowserDialog secure archive download', () => {
  it('keeps a confirmed measured completion when an extra adverse terminal event follows it', async () => {
    const measured = readFileSync(join('python-backend', 'tests', 'fixtures', fileName));
    expect(measured.length).toBe(receipt.size_bytes);
    expect(createHash('sha256').update(measured).digest('hex')).toBe(receipt.sha256);

    const directory = mkdtempSync(join(tmpdir(), 'stingray-archive-terminal-'));
    const destination = join(directory, fileName);
    const grant = 'public-qualification-marker';
    const saveGrantedFile = vi.fn().mockResolvedValue({ path: destination, grant });
    const rawSaveFile = vi.fn();
    const rawShowItemInFolder = vi.fn();
    const onDownloadComplete = vi.fn();
    const cancelStream = vi.fn();
    const originalElectronApi = Object.getOwnPropertyDescriptor(window, 'electronAPI');
    const adverseMessage = 'must not replace confirmed completion';

    try {
      useUIStore.getState().clearNotifications();
      Object.defineProperty(window, 'electronAPI', {
        configurable: true,
        value: { saveGrantedFile, saveFile: rawSaveFile, showItemInFolder: rawShowItemInFolder },
      });
      const listing = vi.spyOn(archiveApi, 'listObservationFiles').mockResolvedValue({
        success: true,
        data: {
          base_url: baseUrl, mission: 'NICER', obsid: '2300020114', total_files: 1,
          files: [{
            path: fileName, name: fileName, is_directory: false, file_type: 'event',
            size_bytes: 1992294, size_display: '1.9 MB', full_url: fileUrl,
          }],
        },
        message: 'Found one file', error: null,
      });
      vi.spyOn(apiClient, 'getPort').mockResolvedValue(8765);
      const events: DownloadToDiskEvent[] = [
        { type: 'progress', bytes_downloaded: receipt.size_bytes, total_bytes: receipt.size_bytes, percent: 100 },
        receipt,
        { type: 'error', error: adverseMessage },
      ];
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          // Both terminal events are already buffered when the dialog confirms completion.
          controller.enqueue(new TextEncoder().encode(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join('')));
        },
        cancel: cancelStream,
      });
      const fetchDownload = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(stream, {
        status: 200, headers: { 'Content-Type': 'text/event-stream' },
      }));

      const view = renderWithProviders(
        <FileBrowserDialog
          open
          onClose={vi.fn()}
          mission="NICER"
          obsid="2300020114"
          obsTime="58827.7332407407"
          targetName="kap01_Cet"
          obsData={{ ra: 49.8399, dec: 3.369774 }}
          onDownloadComplete={onDownloadComplete}
        />,
      );

      try {
        expect(await screen.findByText(fileName)).toBeInTheDocument();
        expect(listing).toHaveBeenCalledOnce();
        await userEvent.click(screen.getByRole('button', { name: 'Download' }));

        expect(saveGrantedFile).toHaveBeenCalledExactlyOnceWith({
          title: 'Save Downloaded File',
          defaultPath: fileName,
          filters: [
            { name: 'FITS Files', extensions: ['fits', 'fits.gz', 'evt', 'evt.gz'] },
            { name: 'All Files', extensions: ['*'] },
          ],
        });
        expect(await screen.findByText(`Downloaded ${fileName} (1.9 MB)`)).toBeInTheDocument();
        await waitFor(() => expect(cancelStream).toHaveBeenCalledOnce());
        expect(fetchDownload).toHaveBeenCalledExactlyOnceWith('http://127.0.0.1:8765/api/archive/download-to-disk', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url: fileUrl, destination_path: destination, destination_grant: grant }),
          signal: expect.any(AbortSignal),
        });
        expect(onDownloadComplete).toHaveBeenCalledExactlyOnceWith();
        expect(screen.getByText(`Downloaded ${fileName} (1.9 MB)`)).toBeInTheDocument();
        expect(screen.queryByText(adverseMessage)).not.toBeInTheDocument();
        expect(screen.queryByText(destination)).not.toBeInTheDocument();
        expect(screen.queryByText(grant)).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Show in Folder' })).not.toBeInTheDocument();
        expect(rawSaveFile).not.toHaveBeenCalled();
        expect(rawShowItemInFolder).not.toHaveBeenCalled();
        expect(useUIStore.getState().notifications).toMatchObject([{
          type: 'success', title: 'Download Complete',
          message: 'The file was securely saved. Use "Local File" to open it.',
        }]);
      } finally {
        view.unmount();
      }
    } finally {
      vi.restoreAllMocks();
      if (originalElectronApi) Object.defineProperty(window, 'electronAPI', originalElectronApi);
      else Reflect.deleteProperty(window, 'electronAPI');
      useUIStore.getState().clearNotifications();
      rmSync(directory, { recursive: true, force: true });
    }
  });
});
