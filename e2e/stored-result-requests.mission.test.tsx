import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { afterAll, beforeAll, expect, it } from 'vitest';
import { apiClient, type ApiResponse } from '@/api/client';
import { correlationApi } from '@/api/correlationApi';
import { deadtimeApi } from '@/api/deadtimeApi';
import { varenergyApi } from '@/api/varenergyApi';
import { resultsApi } from '@/api/resultsApi';
import { publishBackendEpoch } from '@/api/backendEpoch';

const methods = {
  rms: varenergyApi.rmsSpectrum,
  lag: varenergyApi.lagSpectrum,
  excess: varenergyApi.excessVariance,
  variable: varenergyApi.variableEnergySpectrum,
  covariance: varenergyApi.covarianceSpectrum,
  average: varenergyApi.avgCovarianceSpectrum,
  colours: varenergyApi.colorEvolution,
  auto: correlationApi.autoCorrelation,
  cross: correlationApi.crossCorrelation,
  pds: deadtimeApi.pdsCorrection,
  fad: deadtimeApi.fadCorrection,
};
type Method = keyof typeof methods;
let backend: ChildProcessWithoutNullStreams;
let closed: Promise<unknown[]>;
let previous: number;
let inputs: { [K in Method]: Parameters<typeof methods[K]>[0] };

beforeAll(async () => {
  publishBackendEpoch(null, true);
  previous = await apiClient.getPort();
  backend = spawn('python', ['-B', '-m', 'tests.serve_stored_request_forms'], {
    cwd: 'python-backend', stdio: ['pipe', 'pipe', 'pipe'],
  });
  backend.stderr.pipe(process.stderr);
  closed = once(backend, 'close');
  const lines = createInterface({ input: backend.stdout });
  const [line] = await Promise.race([once(lines, 'line'), closed.then(() => { throw new Error('Stored-result service failed startup'); })]);
  const ready = JSON.parse(String(line)) as { port: number; inputs: typeof inputs };
  if (!Number.isInteger(ready.port) || ready.port <= 0 || ready.port > 65535) throw new Error('Invalid loopback service port');
  inputs = ready.inputs;
  await apiClient.setPort(ready.port);
});
afterAll(async () => {
  try {
    backend?.stdin.end();
    const [code] = await closed;
    if (code !== 0) throw new Error(`Stored-result service exited with ${code}`);
  } finally { await apiClient.setPort(previous); }
});

const names = Object.keys(methods) as Method[];
function call<K extends Method>(label: K, named: boolean): Promise<ApiResponse> {
  // The actual server supplies each method's measured input parameters with
  // the current dataset identities rather than replaying obsolete IDs.
  const method = methods[label] as (params: (typeof inputs)[K]) => Promise<ApiResponse>;
  const params = named ? { ...inputs[label], output_name: `kept ${label}` } : inputs[label];
  return method(params);
}

it.each(names)('%s omits or forwards the output name and publishes only the requested genuine product', async (label) => {
  const name = `kept ${label}`;
  const before = await resultsApi.listStoredResults();
  const unnamed = await call(label, false);
  expect(unnamed.success, unnamed.message).toBe(true);
  expect(unnamed.data).not.toBeNull();
  expect(unnamed.stored_result).toBeUndefined();
  expect((await resultsApi.listStoredResults()).data).toEqual(before.data);
  const named = await call(label, true);
  expect(named.success, named.message).toBe(true);
  expect(named.data).toEqual(unnamed.data);
  expect(named.stored_result?.name).toBe(name);
  expect(named.stored_result?.result_id).toBeTruthy();
  const entries = (await resultsApi.listStoredResults()).data!;
  expect(entries).toContainEqual(named.stored_result);
  expect(entries).toHaveLength((before.data?.length ?? 0) + 1);
});
