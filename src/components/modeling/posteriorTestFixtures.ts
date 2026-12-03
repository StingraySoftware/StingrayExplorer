import type { ApiResponse } from '@/api/client';
import type { FittedParameter } from '@/api/modelingApi';
import type { PosteriorFitSource, PSDPosteriorView, ScientificParent } from '@/api/posteriorApi';

type BoundFitSource = PosteriorFitSource & { parent: ScientificParent };

export const firstFitId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
export const secondFitId = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
export const firstPosteriorId = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
export const secondPosteriorId = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd';

export function fittedParameter(name: string, value: number, lower: number, upper: number, fixed = false): FittedParameter {
  return { name, value, initial_value: value, lower, upper, fixed, standard_error: fixed ? null : 0.1, at_bound: false };
}

export const sourceA: BoundFitSource = {
  name: 'stored-fit-a', result_id: firstFitId, backend_session_id: 'fit-session-a',
  parent: { name: 'original-psd-a', result_id: '11111111-1111-4111-8111-111111111111', backend_session_id: 'spectrum-session-a' },
  model: 'constant', norm: 'leahy', n_bins: 4,
  parameters: [fittedParameter('noise', 2, 0.01, 10)],
  eligible: true, reason: null, warnings: ['The original observation has a recorded instrument advisory.'],
  created_at: '2026-11-12T17:00:00.000Z',
};
export const sourceB: BoundFitSource = {
  ...sourceA, name: 'stored-fit-b', result_id: secondFitId, backend_session_id: 'fit-session-b',
  parent: { name: 'original-psd-b', result_id: '22222222-2222-4222-8222-222222222222', backend_session_id: 'spectrum-session-b' },
};

export const complexSource: BoundFitSource = {
  ...sourceA, name: 'complex-stored-fit', model: 'power_law_lorentzian_constant', n_bins: 128,
  parameters: [
    fittedParameter('noise', 2, 0.01, 10),
    fittedParameter('continuum_amplitude', 0, 0, 0, true),
    fittedParameter('continuum_index', 1.25, -1, 4),
    fittedParameter('lorentzian_amplitude', 15, 0, 40),
    fittedParameter('lorentzian_frequency', 5, 3, 8, true),
    fittedParameter('lorentzian_fwhm', 0.8, 0.05, 2),
  ],
};

export function posteriorResult(id = firstPosteriorId, parent = sourceA, reliable = true): PSDPosteriorView {
  return {
    schema: 'stingray-explorer.psd-posterior-view.v1', product_schema: 'stingray-explorer.psd-posterior.v1',
    name: 'recorded-posterior', result_id: id, backend_session_id: 'posterior-session',
    created_at: '2026-11-12T18:00:00.000Z',
    parent_fit: { name: parent.name, result_id: parent.result_id, backend_session_id: parent.backend_session_id },
    source_spectrum: { ...parent.parent }, model: parent.model, norm: parent.norm,
    m: 8, reference_frequency: 1, parameters: parent.parameters,
    priors: { noise: { kind: 'uniform', lower: 0.01, upper: 10 } }, parameter_order: ['noise'],
    summaries: [{ name: 'noise', mean: 2, sd: 0.2, mcse_mean: reliable ? 0.005 : null,
      q025: 1.6, q16: 1.8, q50: 2, q84: 2.2, q975: 2.4 }],
    diagnostics: {
      status: reliable ? 'adequate' : 'insufficient', reliable, method: 'integrated_autocorrelation_time',
      per_parameter: [{ name: 'noise', autocorrelation_time: reliable ? 5 : null,
        effective_sample_size: reliable ? 1600 : null, mcse_mean: reliable ? 0.005 : null,
        steps_per_tau: reliable ? 200 : null, boundary_fraction: 0 }],
      acceptance_fraction: [0.4, 0.5, 0.45, 0.48, 0.52, 0.4, 0.6, 0.5], rhat: null,
      warnings: reliable ? [] : ['This retained chain is too short to assess autocorrelation reliably.'],
      limitations: ['Ensemble diagnostics do not guarantee that every posterior mode was explored.'],
    },
    freq: [1, 2, 3, 4], power: [1, 2, 3, 2],
    predictive: {
      levels: [0.025, 0.16, 0.5, 0.84, 0.975],
      mean_model_quantiles: [[1.6, 1.6, 1.6, 1.6], [1.8, 1.8, 1.8, 1.8], [2, 2, 2, 2], [2.2, 2.2, 2.2, 2.2], [2.4, 2.4, 2.4, 2.4]],
      observed_power_quantiles: [[0.5, 0.5, 0.5, 0.5], [1, 1, 1, 1], [1.9, 1.9, 1.9, 1.9], [3, 3, 3, 3], [4, 4, 4, 4]],
      draws: 64, seed: 73,
    },
    posterior_samples: [[1.8], [2], [2.2], [2]],
    traces: { steps: [0, 500, 999], walker_indices: [0, 1], values: [[[1.8], [2.2]], [[2], [2]], [[2.1], [1.9]]] },
    correlation: [[1]],
    display: { projected: true, export_full_chain_available: true, full_chain_diagnostics_verified: true, original_bins: 4, original_steps: 1000, original_walkers: 8, original_draws: 8000,
      frequency_indices: [0, 1, 2, 3], sample_indices: [0, 1, 2, 3], trace_step_indices: [0, 500, 999], trace_walker_indices: [0, 1] },
    settings: { requested: { fit_name: parent.name, expected_fit_id: parent.result_id, output_name: 'recorded-posterior',
      priors: { noise: { kind: 'uniform', lower: 0.01, upper: 10 } }, walkers: 8, warmup_steps: 20, sample_steps: 1000, seed: 42, predictive_draws: 64 },
    effective: { warmup_discarded: true, retained_steps: 1000, walkers: 8, total_retained_draws: 8000 } },
    rng: { seed: 42, algorithm: 'MT19937' }, warnings: ['Recorded posterior advisory.'],
    provenance: { operation: 'modeling_psd_posterior' },
  };
}

export function response<T>(data: T, warnings: string[] = []): ApiResponse<T> {
  return { success: true, data, message: 'Done', error: null, warnings };
}

export function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } });
}

export function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((complete) => { resolve = complete; });
  return { promise, resolve };
}
