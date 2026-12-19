import { channel } from 'node:diagnostics_channel';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { apiClient, apiHttpFailure } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent, publishBackendEpoch } from '@/api/backendEpoch';
import type { EventListSummary } from '@/api/dataApi';
import type { JobStreamEvent } from '@/types/job';
import { workspaceLifecycleBackend } from './workspaceLifecycleBackend';
import { deferred } from './analysisLifecycleSupport';

const backend = workspaceLifecycleBackend();
beforeAll(async () => backend.start());
afterAll(async () => backend.stop());

it('surfaces actual FastAPI validation detail for an invalid Gaussian probability', async () => {
  const result = await apiClient.post('/api/utilities/statistics/gaussian', { probability: 2 });
  expect(result).toMatchObject({ success: false, data: null, error: 'probability: Input should be less than 1', message: 'probability: Input should be less than 1' });
});

it('surfaces an actual 422 selection failure for measured uncalibrated PI channels', async () => {
  const identity = await backend.command<string>('pi-source');
  const result = await apiClient.post('/api/spectrum/power-spectrum', {
    event_list_name: 'pi_only', expected_dataset_id: identity, dt: 0.125, selection: { energy_range: [0.5, 2] },
  });
  expect(result.success).toBe(false);
  expect(result.message).toBe('This EventList has no calibrated energy column. Use a PI range instead.');
  expect(result.error).toBe(result.message);
});

it('retains genuine failed-conversion advisories and rejects a malformed advisory field', async () => {
  await backend.load('m82');
  const failure = await apiClient.post('/api/utilities/mission-io/convert-pi', {
    event_list_name: 'm82', expected_dataset_id: await backend.identity(), epoch_mjd: -1,
  });
  expect(failure.success).toBe(false);
  expect(failure.warnings?.length).toBeGreaterThan(0);
  // The actual route sends a failure envelope with HTTP 200. Deliberately
  // corrupt only advisory metadata at the pure non-2xx formatting boundary.
  const formatted = apiHttpFailure(422, 'Unprocessable Entity', {
    message: failure.message, ...(failure.error ? { error: failure.error } : {}), warnings: [...failure.warnings!, 42],
  });
  expect(formatted.success).toBe(false);
  expect(formatted.message).toBe(failure.message);
  expect(formatted.warnings).toEqual(failure.warnings);
  if (failure.error) expect(formatted.error).toBe(failure.error);
  else expect(formatted.error).toBe('Unprocessable Entity');
});

it('parses actual job SSE frames with LF and CRLF and sends the stream request to the loopback route', async () => {
  const job = await backend.load('stream-measured', true);
  await backend.command('stream-limit', { count: 2 });
  const iterator = apiClient.stream<JobStreamEvent>('/api/jobs/stream');
  const first = await iterator.next();
  expect(first).toMatchObject({ done: false, value: { type: 'initial_state', jobs: expect.arrayContaining([expect.objectContaining({ id: job.id, status: 'running' })]) } });
  await backend.command('finish', { name: 'stream-measured' });
  const second = await iterator.next();
  expect(second.done).toBe(false);
  expect(second.value).toMatchObject({ job: { id: job.id } });
  expect(await iterator.next()).toEqual({ done: true, value: undefined });
  expect(await backend.command<number>('stream-closed')).toBe(0);
  expect((await backend.requests()).filter(item => item.path === '/api/jobs/stream')).toEqual([
    { path: '/api/jobs/stream', query: '', method: 'GET', accept: 'text/event-stream' },
  ]);
});

it('discards an actual held response when its backend is replaced at the same port', async () => {
  const held = await backend.hold('GET', '/api/data/');
  const request = apiClient.get<EventListSummary[]>('/api/data/');
  await held.wait();
  const continueStop = backend.holdNextStop();
  const port = backend.getPort();
  const restart = backend.restart();
  try {
    expect(captureBackendEpoch().isReady).toBe(false);
    await held.release();
    expect(await request).toMatchObject({ success: false, data: null, error: 'backend_session_changed' });
  } finally { continueStop(); await restart; }
  expect(backend.getPort()).toBe(port);
  expect((await apiClient.get('/api/data/')).data).toEqual([]);
}, 65000);

it('checks the epoch again after asynchronously reading an actual response body', async () => {
  await backend.load('decoding-measured');
  const held = await backend.hold('GET', '/api/data/', 'body');
  const headers = deferred<void>();
  const requests = channel('undici:request:headers');
  const received = (message: unknown) => {
    const observed = message as { request?: { path?: string; origin?: string } };
    if (observed.request?.path === '/api/data/' && observed.request.origin === `http://127.0.0.1:${backend.getPort()}`) headers.resolve();
  };
  requests.subscribe(received);
  try {
    const request = apiClient.get<EventListSummary[]>('/api/data/');
    await held.wait();
    await headers.promise;
    await new Promise<void>(resolve => setImmediate(resolve));
    // Undici has received the real response headers and only its JSON body is
    // gated. Withdraw then restore readiness in the same genuine generation.
    const before = captureBackendEpoch();
    publishBackendEpoch(before.generation, false);
    publishBackendEpoch(before.generation, true);
    expect(isBackendEpochCurrent(before)).toBe(false);
    await held.release();
    expect(await request).toMatchObject({ success: false, error: 'backend_session_changed' });
  } finally { requests.unsubscribe(received); }
  expect((await apiClient.get<EventListSummary[]>('/api/data/')).data?.map(item => item.name)).toEqual(['decoding-measured']);
});

it('does not send an actual request while managed backend readiness is withdrawn', async () => {
  const continueStop = backend.holdNextStop();
  const before = await backend.requests();
  const restart = backend.restart();
  try {
    const result = await apiClient.post('/api/jobs/check-name', { name: 'candidate' });
    expect(result.error).toBe('backend_unavailable');
    expect(await backend.requests()).toEqual(before);
  } finally { continueStop(); await restart; }
}, 65000);

it('closes the actual obsolete event stream without yielding its held snapshot', async () => {
  await backend.load('old-stream');
  await backend.command('stream-pause');
  const iterator = apiClient.stream<JobStreamEvent>('/api/jobs/stream');
  const next = iterator.next();
  await backend.command('stream-held');
  expect(await backend.command<number>('connections')).toBe(1);
  const continueStop = backend.holdNextStop();
  const restarting = backend.restart();
  try {
    await backend.command('stream-release');
    expect(await next).toEqual({ done: true, value: undefined });
    expect(await backend.command<number>('stream-closed')).toBe(0);
  } finally { continueStop(); await restarting; }
}, 65000);
