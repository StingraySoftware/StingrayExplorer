import { act, cleanup, render, waitFor } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import { apiClient } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { logStreamClient } from '@/api/logApi';
import { useLogStore } from '@/store/logStore';
import { BackendStatusProvider } from '@/context/BackendContext';
import LogPanel from '@/components/common/LogPanel';
import type { Job } from '@/types/job';
import { actualJobBackend } from './jobStreamBackend';

const backend = actualJobBackend('tests.serve_renderer_common');
async function streams() {
  const requests = await backend.command<Array<{ path: string }>>('requests');
  return requests.filter(request => request.path === '/api/logs/stream').length;
}
const connections = async () => (await apiClient.get<{ active_connections: number }>('/api/logs/status')).data!.active_connections;

beforeAll(async () => { publishBackendEpoch(null, true); await backend.start(); });
afterEach(async () => {
  cleanup();
  logStreamClient.disconnect();
  await waitFor(async () => expect(await connections()).toBe(0));
  useLogStore.getState().clearLogs();
});
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

it('reconnects after actual SSE transport EOF before the first log and receives the next measured load', async () => {
  await backend.command('log-drop-first');
  await logStreamClient.connect();
  expect(logStreamClient.isConnected()).toBe(false);
  expect(await streams()).toBe(1);
  const job = await backend.command<Job>('load', { name: 'reconnecting-log-measured' });
  expect(job.status).toBe('completed');
  await waitFor(async () => expect(await streams()).toBe(2), { timeout: 5000 });
  await waitFor(() => {
    expect(logStreamClient.isConnected()).toBe(true);
    expect(useLogStore.getState().logs).toEqual(expect.arrayContaining([
      expect.objectContaining({ source: 'python', message: `Local load job ${job.id} completed` }),
    ]));
    const messages = useLogStore.getState().logs.filter(entry => entry.message.includes(job.id)).map(entry => entry.message);
    expect(messages).toEqual([`Submitted local load job ${job.id}`, `Local load job ${job.id} completed`]);
  }, { timeout: 5000 });
});

it('cancels the scheduled actual reconnect on explicit disconnect', async () => {
  const before = await streams();
  await backend.command('load', { name: 'seed-stop-log' });
  await backend.command('log-drop-first');
  await logStreamClient.connect();
  expect(await streams()).toBe(before + 1);
  logStreamClient.disconnect();
  await backend.command('load', { name: 'stopped-log-measured' });
  // Wait beyond the real first reconnect backoff.
  await new Promise(resolve => setTimeout(resolve, 1200));
  expect(await streams()).toBe(before + 1);
  expect(logStreamClient.isConnected()).toBe(false);
  expect(await connections()).toBe(0);
});

it('follows a real same-port backend replacement and retains log ordering without duplicate streams', async () => {
  useLogStore.getState().setOpen(false);
  const panel = render(<BackendStatusProvider source={backend.source}><LogPanel /></BackendStatusProvider>);
  await waitFor(async () => expect(await connections()).toBe(1));
  const old = await backend.command<Job>('load', { name: 'old-log-generation' });
  const oldMessage = `Local load job ${old.id} completed`;
  await waitFor(() => expect(useLogStore.getState().logs.some(log => log.message === oldMessage)).toBe(true), { timeout: 5000 });
  const port = backend.getPort();
  let replacement!: Promise<void>;
  act(() => { replacement = backend.restart(); });
  await act(async () => replacement);
  expect(backend.getPort()).toBe(port);
  await waitFor(async () => expect(await connections()).toBe(1));
  const next = await backend.command<Job>('load', { name: 'new-log-generation' });
  const nextMessage = `Local load job ${next.id} completed`;
  await waitFor(() => expect(useLogStore.getState().logs.some(log => log.message === nextMessage)).toBe(true), { timeout: 5000 });
  const messages = useLogStore.getState().logs.map(log => log.message);
  expect(messages.indexOf(nextMessage)).toBeGreaterThan(messages.indexOf(oldMessage));
  expect(await streams()).toBe(1);
  panel.unmount();
  await waitFor(async () => expect(await connections()).toBe(0));
}, 65000);
