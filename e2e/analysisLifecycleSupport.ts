import { apiClient, type ApiResponse } from '@/api/client';
import dynamical from '@/test/rxteDynamical.json';
import { actualJobBackend } from './jobStreamBackend';

export type Spectrum = typeof dynamical.data;
export type SpectrumResponse = ApiResponse<Spectrum>;

export function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(complete => { resolve = complete; });
  return { promise, resolve };
}

/** Delay delivery of an actual response at the hook boundary to exercise view lifetime. */
export function heldResponse<T>(call: () => Promise<T>) {
  const received = deferred<T>();
  const release = deferred<void>();
  return {
    received: received.promise,
    release: () => release.resolve(),
    async run() {
      const actual = await call();
      received.resolve(actual);
      await release.promise;
      return actual;
    },
  };
}

export function analysisBackend() {
  const backend = actualJobBackend();
  let dataset = '';
  let count = 0;
  const load = async () => { dataset = await backend.command<string>('analysis-source'); };
  return {
    ...backend,
    async start() { await backend.start(); await load(); },
    async restart() { await backend.restart(); await load(); },
    async spectrum(profile: 'rounded' | 'exact' | 'invalid' = 'rounded'): Promise<SpectrumResponse> {
      const [dt, segment_size] = profile === 'rounded' ? [0.06250001, 8.01]
        : profile === 'exact' ? [0.125, 8] : [0.0625, 512];
      return apiClient.post<Spectrum>('/api/spectrum/dynamical-power-spectrum', {
        event_list_name: 'm82', expected_dataset_id: dataset, dt, segment_size, norm: 'leahy',
        output_name: 'hook-spectrum-' + ++count, background: false,
      });
    },
    async conversionFailure(): Promise<SpectrumResponse> {
      // Deliberately invalid calibration epoch for the loaded real observation.
      return apiClient.post<Spectrum>('/api/utilities/mission-io/convert-pi', {
        event_list_name: 'm82', expected_dataset_id: dataset, epoch_mjd: -1,
      });
    },
    backgroundStart() {
      return apiClient.post<{ job_id: string }>('/api/spectrum/dynamical-power-spectrum', {
        event_list_name: 'm82', expected_dataset_id: dataset, dt: 0.06250001, segment_size: 8.01,
        norm: 'leahy', output_name: 'background-success', background: true,
      });
    },
    correlation() {
      return apiClient.post<Record<string, unknown>>('/api/correlation/auto-correlation', {
        event_list_name: 'm82', expected_dataset_id: dataset, dt: 0.125, mode: 'same', norm: 'none',
        output_name: 'hook-correlation',
      });
    },
    status: () => backend.source.getBackendStatus(),
  };
}
