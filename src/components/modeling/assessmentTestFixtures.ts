import type { ApiResponse } from '@/api/client';
import type {
  AssessmentFitInput, AssessmentInputs, AssessmentObservedFit, AssessmentPosteriorInput,
  AssessmentTail, PSDAssessmentView,
} from '@/api/assessmentApi';
import type { ScientificParent } from '@/api/posteriorApi';

export const firstAssessmentId = '99999999-9999-4999-8999-999999999999';
export const secondAssessmentId = '88888888-8888-4888-8888-888888888888';

const parameter = (name: string, value: number, lower: number, upper: number, fixed = false) => ({
  name, value, initial_value: value, lower, upper, fixed,
  standard_error: fixed ? null : 0.1, at_bound: false,
});

export const spectrumA = {
  name: 'original-assessment-psd-a', result_id: '11111111-1111-4111-8111-111111111111',
  backend_session_id: 'spectrum-session-a',
};
export const spectrumB = {
  name: 'original-assessment-psd-b', result_id: '22222222-2222-4222-8222-222222222222',
  backend_session_id: 'spectrum-session-b',
};
export const nullFitA: AssessmentFitInput & { parent: ScientificParent } = {
  name: 'continuum-a', result_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', backend_session_id: 'null-fit-session-a',
  parent: spectrumA, model: 'power_law_constant', norm: 'leahy', n_bins: 16, m: 8,
  frequency_range: [1, 16], created_at: '2026-11-15T12:00:00.000Z',
  parameters: [parameter('noise', 2, 0.1, 10), parameter('continuum_amplitude', 1, 0, 20), parameter('continuum_index', 1, 0, 4)],
  eligible: true, reason: null as string | null, warnings: ['Original PSD instrument advisory.'],
};
export const alternativeFitA: AssessmentFitInput & { parent: ScientificParent } = {
  ...nullFitA, name: 'lorentzian-a', result_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', backend_session_id: 'alternative-fit-session-a',
  model: 'power_law_lorentzian_constant',
  parameters: [...nullFitA.parameters, parameter('lorentzian_amplitude', 1, 0, 20), parameter('lorentzian_frequency', 5, 1, 16), parameter('lorentzian_fwhm', 1.5, 1, 3)],
};
export const nullFitB = {
  ...nullFitA, name: 'continuum-b', result_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc', backend_session_id: 'null-fit-session-b', parent: spectrumB,
};
export const alternativeFitB = {
  ...alternativeFitA, name: 'lorentzian-b', result_id: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd', backend_session_id: 'alternative-fit-session-b', parent: spectrumB,
};
export const alternativePeerA = {
  ...alternativeFitA, name: 'lorentzian-a-peer', result_id: '77777777-7777-4777-8777-777777777777', backend_session_id: 'alternative-fit-session-a-peer',
};
const fitIdentity = (fit: { name: string; result_id: string; backend_session_id: string }) => ({ name: fit.name, result_id: fit.result_id, backend_session_id: fit.backend_session_id });
export const nullPosteriorA: AssessmentPosteriorInput = {
  name: 'continuum-posterior-a', result_id: 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee', backend_session_id: 'posterior-session-a',
  parent_fit: fitIdentity(nullFitA), source_spectrum: spectrumA, model: 'power_law_constant',
  diagnostics: {
    status: 'adequate', reliable: true, method: 'integrated_autocorrelation_time',
    per_parameter: nullFitA.parameters.map((row) => ({ name: row.name, autocorrelation_time: 5, effective_sample_size: 1600, mcse_mean: 0.005, steps_per_tau: 200, boundary_fraction: 0 })),
    acceptance_fraction: [0.4, 0.5, 0.45, 0.48, 0.52, 0.4, 0.6, 0.5],
    warnings: [], limitations: ['Ensemble diagnostics do not establish exploration of every posterior mode.'], rhat: null,
  }, eligible: true, reason: null,
  warnings: ['Null posterior advisory.'], created_at: '2026-11-15T12:10:00.000Z',
};
export const nullPosteriorB = {
  ...nullPosteriorA, name: 'continuum-posterior-b', result_id: 'ffffffff-ffff-4fff-8fff-ffffffffffff', backend_session_id: 'posterior-session-b',
  parent_fit: fitIdentity(nullFitB), source_spectrum: spectrumB,
};
export const posteriorPeerA = {
  ...nullPosteriorA, name: 'continuum-posterior-a-peer', result_id: '66666666-6666-4666-8666-666666666666', backend_session_id: 'posterior-session-a-peer',
};

export function assessmentCatalog(): AssessmentInputs {
  return structuredClone({ fits: [nullFitA, alternativeFitA, alternativePeerA, nullFitB, alternativeFitB], posteriors: [nullPosteriorA, posteriorPeerA, nullPosteriorB] });
}

/** Display-only fixture deliberately keeps fewer rows than the full trial count. */
export function assessmentResult(id = firstAssessmentId): PSDAssessmentView & { failures: Array<{ index: number; stage: string; message: string }> } {
  const freq = [1, 2, 3, 4, 5];
  const power = [3, 2.5, 2.3333333333, 2.25, 4.4];
  const fit = (alternative: boolean): AssessmentObservedFit => ({
    parameters: structuredClone(alternative ? alternativeFitA.parameters : nullFitA.parameters),
    model_power: alternative ? [3, 2.5, 2.4, 2.8, 4.3] : [3, 2.5, 2.3333333333, 2.25, 2.2],
    statistics: {
      log_likelihood: alternative ? -22 : -25, negative_log_likelihood: alternative ? 22 : 25,
      deviance: alternative ? 44 : 50, saturated_deviance: alternative ? 1 : 7,
      aic: 56, bic: alternative ? 60.6 : 58.3, n_bins: 16, n_free: alternative ? 6 : 3,
    },
    convergence: { success: true, status: 0, message: 'Converged', iterations: 20, evaluations: 22, selected_start: 0, starts_attempted: 3, starts_converged: 3, gradient_norm: 0.000001 },
  });
  const tail = (observed: number, exceedances: 8 | 16): AssessmentTail => ({
    observed, exceedances, successful_trials: 64, failed_trials: 0, total_trials: 64,
    // Independent beta-quantile references for the 95% Clopper–Pearson bounds.
    estimate: exceedances / 64, interval: exceedances === 8
      ? [0.05554279117960204, 0.23152630596600407]
      : [0.15015557408527275, 0.3739904568818191], confidence: 0.95,
    method: 'clopper_pearson_with_unknown_failures', status: 'complete', resolution: 1 / 64,
  });
  return {
    schema: 'stingray-explorer.psd-assessment-view.v1', product_schema: 'stingray-explorer.psd-assessment.v1',
    name: 'recorded-assessment', result_id: id, backend_session_id: 'assessment-session',
    created_at: '2026-11-15T12:20:00.000Z', status: 'complete',
    null_fit: fitIdentity(nullFitA), alternative_fit: fitIdentity(alternativeFitA),
    null_posterior: fitIdentity(nullPosteriorA), source_spectrum: { ...spectrumA },
    norm: 'leahy', m: 8, freq, power,
    observed: { null_fit: fit(false), alternative_fit: fit(true), lrt: 6, highest_outlier: 4, highest_outlier_frequency: 5, highest_outlier_index: 4 },
    trials: {
      index: [0, 21, 42, 63], posterior_draw_index: [13, 105, 280, 600], success: [true, true, true, true],
      null_log_likelihood: [-25, -26, -27, -24], alternative_log_likelihood: [-24.5, -25, -25.5, -22],
      lrt: [1, 2, 3, 4], highest_outlier: [2, 3, 4, 5], highest_outlier_frequency: [2, 3, 4, 5],
      null_parameters: [[2, 1, 1], [2, 1, 1], [2, 1, 1], [2, 1, 1]],
      alternative_parameters: [[2, 1, 1, 1, 5, 1.5], [2, 1, 1, 1, 5, 1.5], [2, 1, 1, 1, 5, 1.5], [2, 1, 1, 1, 5, 1.5]],
      simulated_parameters: [[2, 1, 1], [2, 1, 1], [2, 1, 1], [2, 1, 1]],
    },
    tail: { lrt: tail(6, 8), highest_outlier: tail(4, 16) },
    failures: [],
    protocol: {
      method: 'posterior_predictive_refit', null_model: 'power_law_constant', alternative_model: 'power_law_lorentzian_constant',
      frequency_range: [1, 16], centroid_range: [1, 16], fwhm_range: [1, 3],
      max_iterations: 500, starts: 3, seed: 42, simulations: 64,
    },
    rng: { algorithm: 'PCG64', seed: 42 },
    settings: {
      requested: {
        null_fit_name: nullFitA.name, expected_null_fit_id: nullFitA.result_id,
        alternative_fit_name: alternativeFitA.name, expected_alternative_fit_id: alternativeFitA.result_id,
        posterior_name: nullPosteriorA.name, expected_posterior_id: nullPosteriorA.result_id,
        output_name: 'recorded-assessment', simulations: 64, seed: 42, max_iterations: 500, starts: 3,
      },
      effective: { simulations: 64, successful_trials: 64, failed_trials: 0 },
    },
    limitations: ['Assessment remains conditional on the declared continuum model and priors.'],
    warnings: ['Recorded assessment advisory.'], provenance: { operation: 'modeling_psd_assessment' },
    display: {
      projected: true, export_full_trials_available: true, full_calibration_verified: true,
      original_bins: 16, original_trials: 64, frequency_indices: [0, 1, 2, 3, 4], trial_indices: [0, 21, 42, 63],
    },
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
