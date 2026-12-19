import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { dataApi, type EventListSummary } from '@/api/dataApi';
import { BackendStatusProvider, useBackendContext } from '@/context/BackendContext';
import { captureBackendEpoch, publishBackendEpoch, subscribeBackendEpoch } from '@/api/backendEpoch';
import { actualJobBackend } from './jobStreamBackend';
import { deferred, heldResponse } from './analysisLifecycleSupport';

const backend = actualJobBackend();
const key = ['scientific-objects'];
const clients: QueryClient[] = [];
async function load(name: string) {
  await backend.command('submit', { name, paused: false });
  await backend.command('finish', { name });
}
async function catalogue() {
  const response = await dataApi.listEventLists();
  expect(response.success).toBe(true);
  return response.data!;
}
function Consumer({ query }: { query: () => Promise<EventListSummary[]> }) {
  const backend = useBackendContext();
  const objects = useQuery({ queryKey: key, queryFn: query, enabled: backend.isReady, retry: false });
  return <span>{backend.generation}:{objects.data?.map(item => item.name).join(',') ?? 'loading'}</span>;
}
function setup(query: () => Promise<EventListSummary[]>, independent = false) {
  function Independent() {
    const objects = useQuery({ queryKey: key, queryFn: query, retry: false });
    return <span>{objects.data?.map(item => item.name).join(',') ?? 'independent-loading'}</span>;
  }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  render(<QueryClientProvider client={client}>
    <BackendStatusProvider source={backend.source}>
      {independent ? <Independent /> : <Consumer query={query} />}
    </BackendStatusProvider>
  </QueryClientProvider>);
  return client;
}

beforeAll(async () => backend.start());
afterEach(() => { cleanup(); for (const client of clients.splice(0)) client.clear(); });
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

it('clears actual measured datasets on same-port replacement before returning new data', async () => {
  await load('old-first');
  const initial = await backend.source.getBackendStatus();
  const ready = deferred<void>();
  const fresh = heldResponse(async () => { await ready.promise; return catalogue(); });
  let calls = 0;
  const client = setup(() => calls++ === 0 ? catalogue() : fresh.run());
  expect(await screen.findByText(`${initial.generation}:old-first`)).toBeInTheDocument();
  const previous = client.getQueryData<EventListSummary[]>(key)!;
  expect(previous[0].n_events).toBe(17);
  let restart!: Promise<void>;
  act(() => {
    restart = backend.restart();
    expect(client.getQueryData(key)).toBeUndefined();
    expect(captureBackendEpoch().generation).toBe(initial.generation + 1);
  });
  expect(screen.queryByText(/old-first/)).not.toBeInTheDocument();
  await act(async () => restart);
  expect(backend.getPort()).toBe(initial.port);
  await load('new-first');
  ready.resolve();
  const actual = await fresh.received;
  expect(await screen.findByText(`${initial.generation + 1}:loading`)).toBeInTheDocument();
  await act(async () => fresh.release());
  expect(await screen.findByText(`${initial.generation + 1}:new-first`)).toBeInTheDocument();
  expect(client.getQueryData(key)).toEqual(actual);
  expect(actual[0].dataset_id).not.toBe(previous[0].dataset_id);
  expect(calls).toBe(2);
}, 65000);

it('discards a late actual old-generation query that ignores AbortSignal', async () => {
  await backend.restart(); await load('late-old');
  const abandoned = heldResponse(catalogue);
  const ready = deferred<void>();
  const fresh = heldResponse(async () => { await ready.promise; return catalogue(); });
  let calls = 0;
  const client = setup(() => calls++ === 0 ? abandoned.run() : fresh.run());
  const old = await abandoned.received;
  expect(old.map(item => item.name)).toEqual(['late-old']);
  await act(async () => backend.restart());
  await load('late-new'); ready.resolve();
  const actual = await fresh.received;
  await act(async () => fresh.release());
  await screen.findByText(/:late-new/);
  await act(async () => abandoned.release());
  expect(client.getQueryData(key)).toEqual(actual);
  expect(screen.queryByText(/late-old/)).not.toBeInTheDocument();
  expect(calls).toBe(2);
}, 90000);

it('clears measured objects on actual process exit and stays empty until replacement is ready', async () => {
  await backend.restart(); await load('exit-old');
  let calls = 0;
  const client = setup(() => { calls++; return catalogue(); });
  await screen.findByText(/:exit-old/);
  await act(async () => backend.exitUnexpectedly());
  expect(client.getQueryData(key)).toBeUndefined();
  expect(screen.queryByText(/exit-old/)).not.toBeInTheDocument();
  expect(calls).toBe(1);
  await act(async () => backend.restart());
  await waitFor(() => expect(client.getQueryData(key)).toEqual([]));
  expect(calls).toBe(2);
  expect(screen.queryByText(/exit-old/)).not.toBeInTheDocument();
}, 90000);

it('clears old measured objects for mounted observers that do not consume backend context', async () => {
  await load('independent-old');
  const ready = deferred<void>();
  const fresh = heldResponse(async () => { await ready.promise; return catalogue(); });
  let calls = 0;
  const client = setup(async () => {
    if (calls++ > 0) return fresh.run();
    // This consumer has no context gate. Its first real request waits for the
    // provider's actual IPC handshake rather than returning unavailable.
    if (!captureBackendEpoch().isReady) {
      await new Promise<void>(resolve => {
        const unsubscribe = subscribeBackendEpoch(() => {
          if (captureBackendEpoch().isReady) { unsubscribe(); resolve(); }
        });
      });
    }
    return catalogue();
  }, true);
  await screen.findByText('independent-old');
  let restart!: Promise<void>;
  act(() => { restart = backend.restart(); });
  await waitFor(() => expect(screen.queryByText('independent-old')).not.toBeInTheDocument());
  await act(async () => restart);
  await load('independent-new'); ready.resolve();
  const actual = await fresh.received;
  await act(async () => fresh.release());
  expect(await screen.findByText('independent-new')).toBeInTheDocument();
  expect(client.getQueryData(key)).toEqual(actual);
}, 65000);
