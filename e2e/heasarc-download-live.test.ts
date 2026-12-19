import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import { archiveApi, type DownloadToDiskEvent } from '@/api/archiveApi';
import { apiClient } from '@/api/client';

interface GrantedDownload {
  url: string;
  destination_path: string;
  destination_grant: string;
}

interface Handshake {
  port: number;
  complete: GrantedDownload;
  cancel: GrantedDownload;
}

it('uses real write grants and SSE, verifies a measured ASCA receipt and aborts a genuine NuSTAR transfer', async () => {
  const previous = await apiClient.getPort();
  const child = spawn('python', ['-B', '-m', 'tests.serve_heasarc_download'], {
    cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
  });
  const closed = once(child, 'close');
  const output = createInterface({ input: child.stdout });
  try {
    const [line] = await Promise.race([
      once(output, 'line'),
      closed.then(() => { throw new Error('HEASARC download server did not start'); }),
    ]);
    const session = JSON.parse(String(line)) as Handshake;
    expect(session.port).toBeGreaterThan(0);
    expect(session.port).toBeLessThan(65536);
    expect(window.electronAPI).toBeUndefined();
    await apiClient.setPort(session.port);
    const status = async () => {
      const response = await fetch(`http://127.0.0.1:${session.port}/qualification/status`);
      expect(response.status).toBe(200);
      return response.json();
    };

    const received: DownloadToDiskEvent[] = [];
    for await (const event of archiveApi.downloadToDiskSSE(session.complete)) {
      received.push(event);
    }
    const receipt = received.at(-1);
    expect(received.length).toBeGreaterThan(1);
    expect(received.slice(0, -1).every(event => event.type === 'progress')).toBe(true);
    expect(receipt).toEqual({
      type: 'complete', file_name: 'ad60000000g200270l.evt.gz', size_bytes: 61289,
      sha256: 'b3023157b0eb72269003e517a56c2a202532f702297415d7989ea0092f3e83d5', warnings: [],
    });
    if (receipt?.type !== 'complete') throw new Error('The measured event was not published');
    expect(Object.keys(receipt).sort()).toEqual(['file_name', 'sha256', 'size_bytes', 'type', 'warnings']);
    expect(receipt.size_bytes).toBeGreaterThan(0);
    expect(receipt.sha256).toMatch(/^[a-f0-9]{64}$/);
    const artifact = (await status()).published;
    expect(artifact).toMatchObject({ file_name: receipt.file_name, size_bytes: receipt.size_bytes, sha256: receipt.sha256 });
    expect(artifact.event_rows).toBe(3038);
    expect(artifact.mission).toBe('ASCA');
    expect(artifact.integrity).toEqual([
      { name: 'PRIMARY', checksum: 1, datasum: 1 },
      { name: 'EVENTS', checksum: 1, datasum: 1 },
      { name: 'STDGTI', checksum: 1, datasum: 1 },
    ]);
    // The independently reopened actual FITS event file supplies receipt
    // evidence while the test-only write grant remains inside the test session.

    const retry: DownloadToDiskEvent[] = [];
    for await (const event of archiveApi.downloadToDiskSSE(session.complete)) retry.push(event);
    expect(retry).toEqual([{ type: 'error', error: 'A file already exists at the selected destination' }]);

    const abort = new AbortController();
    let progress = false;
    const consume = async () => {
      for await (const event of archiveApi.downloadToDiskSSE({ ...session.cancel, signal: abort.signal })) {
        expect(event.type).toBe('progress');
        if (!progress) {
          progress = true;
          abort.abort();
        }
      }
    };
    await expect(consume()).rejects.toMatchObject({ name: 'AbortError' });
    expect(progress).toBe(true);
    await waitFor(async () => {
      expect(await status()).toMatchObject({
        published: { sha256: receipt.sha256 }, cancelled_file_present: false,
        staging_count: 0, writer_count: 0, datasets: [], requests: { complete: 2, cancel: 1 },
      });
    }, { timeout: 30_000 });
  } finally {
    output.close();
    child.stdin.end();
    const [code] = await closed;
    await apiClient.setPort(previous);
    expect(code).toBe(0);
  }
});
