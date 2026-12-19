import { waitFor } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import { apiClient } from '@/api/client';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { logStreamClient } from '@/api/logApi';
import { useLogStore } from '@/store/logStore';
import type { Job } from '@/types/job';
import { actualJobBackend } from './jobStreamBackend';

interface LogMessage {
  type: 'log' | 'heartbeat';
  id?: string;
  message?: string;
}
interface ObservedLogs {
  messages: LogMessage[];
  close: () => Promise<void>;
}
const backend = actualJobBackend('tests.serve_renderer_common');
const clients: ObservedLogs[] = [];

function observe(): ObservedLogs {
  const controller = new AbortController();
  const messages: LogMessage[] = [];
  const finished = (async () => {
    try {
      for await (const event of apiClient.stream<LogMessage>('/api/logs/stream', controller.signal)) {
        if (event.type === 'log') messages.push(event);
      }
    } catch (error) { if (!controller.signal.aborted) throw error; }
  })();
  const result = { messages, async close() { controller.abort(); await finished; } };
  clients.push(result);
  return result;
}

const status = async () => (await apiClient.get<{ active_connections: number; queue_size: number }>('/api/logs/status')).data!;
const measuredLogs = (job: Job) => [
  `Submitted local load job ${job.id}`,
  `Local load job ${job.id} completed`,
];
const forJob = (events: LogMessage[], job: Job) => events.filter(event => event.message?.includes(job.id)).map(event => event.message);
const idsFor = (events: LogMessage[], job: Job) => events.filter(event => event.message?.includes(job.id)).map(event => event.id);
const waitJob = (client: ObservedLogs, job: Job) => waitFor(() => expect(forJob(client.messages, job)).toEqual(measuredLogs(job)), { timeout: 5000 });

beforeAll(async () => { publishBackendEpoch(null, true); await backend.start(); });
afterEach(async () => {
  logStreamClient.disconnect();
  for (const client of clients.splice(0)) await client.close();
  await waitFor(async () => expect((await status()).active_connections).toBe(0));
  useLogStore.getState().clearLogs();
});
afterAll(async () => backend.stop());

it('delivers every actual measured load log in order to both concurrent live SSE clients', async () => {
  const first = observe();
  await waitFor(async () => expect((await status()).active_connections).toBe(1));
  const second = observe();
  await waitFor(async () => expect((await status()).active_connections).toBe(2));
  const job = await backend.command<Job>('load', { name: 'broadcast-log-observation' });
  expect(job.status).toBe('completed');
  await waitFor(() => {
    expect(forJob(first.messages, job)).toEqual(measuredLogs(job));
    expect(forJob(second.messages, job)).toEqual(measuredLogs(job));
  }, { timeout: 5000 });
  const firstIds = idsFor(first.messages, job);
  expect(firstIds).toEqual([expect.any(String), expect.any(String)]);
  expect(new Set(firstIds).size).toBe(2);
  expect(idsFor(second.messages, job)).toEqual(firstIds);
  await first.close();
  await waitFor(async () => expect((await status()).active_connections).toBe(1));
  const following = await backend.command<Job>('load', { name: 'remaining-reader-observation' });
  await waitJob(second, following);
  expect(forJob(first.messages, following)).toEqual([]);
});

it('replays retained actual measured history to a new subscriber after all prior readers disconnect', async () => {
  const first = observe();
  await waitFor(async () => expect((await status()).active_connections).toBe(1));
  const job = await backend.command<Job>('load', { name: 'retained-log-observation' });
  await waitJob(first, job);
  await first.close();
  await waitFor(async () => expect((await status()).active_connections).toBe(0));
  const second = observe();
  await waitFor(async () => expect((await status()).active_connections).toBe(1));
  await waitJob(second, job);
  expect(idsFor(second.messages, job)).toEqual(idsFor(first.messages, job));
});

it('preserves displayed record order while replaying actual history on frontend reconnect without duplicates', async () => {
  void logStreamClient.connect();
  await waitFor(async () => expect((await status()).active_connections).toBe(1));
  const first = await backend.command<Job>('load', { name: 'frontend-history-observation' });
  const displayed = () => useLogStore.getState().logs;
  await waitFor(() => expect(displayed().filter(log => log.message.includes(first.id)).map(log => log.message)).toEqual(measuredLogs(first)));
  logStreamClient.disconnect();
  await waitFor(async () => expect((await status()).active_connections).toBe(0));
  void logStreamClient.connect();
  await waitFor(() => expect(logStreamClient.isConnected()).toBe(true));
  const second = await backend.command<Job>('load', { name: 'frontend-new-observation' });
  await waitFor(() => {
    const records = displayed().filter(log => log.message.includes(first.id) || log.message.includes(second.id));
    expect(records.map(log => log.message)).toEqual([...measuredLogs(first), ...measuredLogs(second)]);
  }, { timeout: 5000 });
  // User-cleared logs stay cleared when a connection replays its retained
  // history. Fresh measured work still arrives normally.
  useLogStore.getState().clearLogs();
  logStreamClient.disconnect();
  await waitFor(async () => expect((await status()).active_connections).toBe(0));
  void logStreamClient.connect();
  await waitFor(() => expect(logStreamClient.isConnected()).toBe(true));
  const third = await backend.command<Job>('load', { name: 'frontend-after-clear-observation' });
  await waitFor(() => {
    expect(displayed().filter(log => log.message.includes(first.id) || log.message.includes(second.id))).toEqual([]);
    expect(displayed().filter(log => log.message.includes(third.id)).map(log => log.message)).toEqual(measuredLogs(third));
  }, { timeout: 5000 });
});
