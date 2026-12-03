import type { ApiResponse } from '@/api/client';
import type { FitParameterInput } from '@/api/modelingApi';
import type {
  GenerateObservationRequest, InjectionRecoveryRequest, InjectionRecoveryView,
  ObservationInput, ObservationRecipe, RecoveryMetric, SimulatedObservationView,
} from '@/types/simulator';

export const firstObservationId = '11111111-1111-4111-8111-111111111111';
export const secondObservationId = '22222222-2222-4222-8222-222222222222';
export const firstRecoveryId = '33333333-3333-4333-8333-333333333333';
export const secondRecoveryId = '44444444-4444-4444-8444-444444444444';
export const firstGeneratedObservationId = '55555555-5555-4555-8555-555555555555';
export const secondGeneratedObservationId = '66666666-6666-4666-8666-666666666666';

export function observationRecipe(): ObservationRecipe {
  return {
    duration: 64, dt: 0.015625, mean_rate: 200, red_rms: 0.1, red_timescale: 2,
    qpo_rms: 0.2, qpo_frequency: 8, qpo_fwhm: 1, segment_size: 8,
    gti: [[0, 16], [24, 64]], generate_events: false,
  };
}

export const observationA: ObservationInput = {
  name: 'stored-observation-a', result_id: firstObservationId, backend_session_id: 'observation-session-a',
  created_at: '2026-11-16T10:00:00.000Z', recipe: { requested: observationRecipe(), effective: { ...observationRecipe() } },
  native_outputs: {}, psd: { status: 'available', reason: null, m: 7, df: 0.125, norm: 'leahy', segments_used: 7, n_bins: 255 },
  eligible: true, reason: null, warnings: ['Stored observation advisory.'],
};
export const observationB: ObservationInput = {
  ...observationA, name: 'stored-observation-b', result_id: secondObservationId,
  backend_session_id: 'observation-session-b', recipe: { requested: observationRecipe(), effective: { ...observationRecipe() } },
};

export function recoveryParameters(): Record<string, FitParameterInput> {
  return {
    noise: { value: 2, lower: 0.1, upper: 100, fixed: false },
    continuum_amplitude: { value: 0, lower: 0, upper: 1000, fixed: true },
    continuum_index: { value: 1, lower: -5, upper: 10, fixed: true },
    lorentzian_amplitude: { value: 0, lower: 0, upper: 100, fixed: false },
    lorentzian_frequency: { value: 8, lower: 4, upper: 12, fixed: false },
    lorentzian_fwhm: { value: 1, lower: 0.125, upper: 4, fixed: false },
  };
}

export function generationRequest(): GenerateObservationRequest {
  return { output_name: 'recorded-observation', recipe: { ...observationRecipe(), gti: null }, seed: 41, background: true };
}

export function recoveryRequest(): InjectionRecoveryRequest {
  return {
    observation_name: observationA.name, expected_observation_id: observationA.result_id,
    output_name: 'recorded-recovery', calibration_trials: 64, null_trials: 32, injection_trials: 32,
    injection_rms: [0.1, 0.25], alpha: 0.05, localization_tolerance_hz: null,
    min_freq: 2, max_freq: 16, parameters: recoveryParameters(), seed: 42, max_iterations: 500, starts: 3,
    background: true,
  };
}

export function observationView(id = firstGeneratedObservationId, request = generationRequest()): SimulatedObservationView {
  const { background: _, ...requested } = request;
  return {
    schema: 'stingray-explorer.simulated-observation-view.v1', product_schema: 'stingray-explorer.simulated-observation.v1',
    name: request.output_name, result_id: id, backend_session_id: 'generated-observation-session',
    created_at: '2026-11-16T10:05:00.000Z', status: 'generated',
    recipe: { requested: structuredClone(request.recipe), effective: { ...structuredClone(request.recipe) } },
    time: [0.0078125, 21.3359375, 42.6640625, 63.9921875],
    latent_rate: [190, 210, 195, 205], counts: [4, 0, 6, 2], observed_mask: [true, true, true, true],
    gti: request.recipe.gti ?? [[0, request.recipe.duration]],
    diagnostics: { expected_full_photons: 12800, expected_observed_photons: 12800, realized_full_counts: 12934, realized_observed_counts: 12934, observed_bins: 4096 },
    psd: {
      status: 'available', reason: null,
      data: { freq: [0.125, 10.625, 21.25, 31.875], power: [2.3, 1.8, 2.2, 1.9], m: 8, norm: 'leahy',
        df: 0.125, dt: 0.015625, n: 512, segment_size: 8, segment_bins: 512, segments_used: 8, warnings: ['Recorded PSD advisory.'] },
    },
    native_outputs: {
      light_curve: { name: `${request.output_name}_lc`, result_id: '77777777-7777-4777-8777-777777777777', backend_session_id: 'generated-observation-session' },
      power_spectrum: { name: `${request.output_name}_psd`, result_id: '88888888-8888-4888-8888-888888888888', backend_session_id: 'generated-observation-session' },
      event_list: null,
    },
    rng: { algorithm: 'PCG64', seed: request.seed },
    settings: { requested, effective: { grid_bins: 4096, observed_bins: 4096, segments_used: 8 } },
    warnings: ['Recorded observation advisory.'],
    limitations: ['Latent oscillator settings are recipe parameters, not exact fitted PSD truth.'],
    provenance: { operation: 'simulate_observation' },
    display: {
      projected: true, display_only: true, full_data_included: false, export_full_product_available: true, full_record_verified: true,
      original_bins: 4096, time_indices: [0, 1365, 2730, 4095], psd_frequency_indices: [0, 84, 169, 254], original_psd_bins: 255,
      original_events: 0, event_times_included: false, bin_sampling: 'Declared bounded index sampling',
    },
  };
}

function metric(detections: number, estimate: number, interval: [number, number]): RecoveryMetric {
  return { detections, valid_trials: 32, unknown_trials: 0, total_trials: 32, estimate, interval,
    confidence: 0.95, method: 'clopper_pearson_with_unknown_outcomes', status: 'complete' };
}

export function recoveryView(id = firstRecoveryId, request = recoveryRequest()): InjectionRecoveryView {
  const { background: _, ...requested } = request;
  const parent = request.observation_name === observationB.name ? observationB : observationA;
  return {
    schema: 'stingray-explorer.qpo-recovery-view.v1', product_schema: 'stingray-explorer.qpo-recovery.v1',
    name: request.output_name, result_id: id, backend_session_id: 'recovery-session', created_at: '2026-11-16T10:10:00.000Z',
    status: 'complete', parent_observation: { name: parent.name, result_id: parent.result_id, backend_session_id: parent.backend_session_id },
    recipe: structuredClone(parent.recipe),
    protocol: { min_freq: request.min_freq, max_freq: request.max_freq, parameters: structuredClone(request.parameters),
      localization_tolerance_hz: request.localization_tolerance_hz ?? parent.recipe.effective.qpo_fwhm,
      calibration_recipe_qpo_rms: 0, heldout_null_recipe_qpo_rms: 0, simulation_method: 'positive_log_gaussian_cox' },
    effective_injection_rms: [...request.injection_rms],
    axes: { time: [0.0078125, 21.3359375, 42.6640625, 63.9921875], observed_mask: [true, false, true, true], gti: structuredClone(parent.recipe.effective.gti ?? [[0, parent.recipe.effective.duration]]), freq: [2, 6, 10, 16] },
    trials: {
      index: [0, 63, 64, 95, 96, 127, 128, 159], role: [0, 0, 1, 1, 2, 2, 2, 2], injection_index: [-1, -1, -1, -1, 0, 0, 1, 1],
      trial_index: [0, 63, 0, 31, 0, 31, 0, 31], qpo_rms: [0, 0, 0, 0, 0.1, 0.1, 0.25, 0.25],
      success: [true, true, true, true, true, true, true, true], generation_success: [true, true, true, true, true, true, true, true],
      m: [7, 7, 7, 7, 7, 7, 7, 7], null_log_likelihood: [-23, -24, -22, -26, -25, -25, -23, -25],
      alternative_log_likelihood: [-22, -22, -21, -24, -23, -20, -19, -18], lrt: [2, 4, 2, 4, 4, 10, 8, 14],
      detected: [false, false, false, false, false, true, true, true], decision_valid: [true, true, true, true, true, true, true, true],
      localized: [false, false, false, false, false, true, false, true], fitted_centroid_offset_hz: [0, 0, 0, 0, 0, 0.2, 2, 0.1],
    },
    threshold: { status: 'available', alpha: request.alpha, calibration_trials: 64, successful_trials: 64, failed_trials: 0,
      rank: 62, value: 6.5, comparison: 'strict_greater_than', exchangeability_bound: 3 / 65,
      method: 'finite_upper_rank_v1', reason: null },
    metrics: {
      heldout_null: metric(1, 1 / 32, [0.0007908685979525573, 0.16217099418151154]),
      injected: [
        { ...metric(6, 6 / 32, [0.07207616545849763, 0.3643923098640901]), injection_index: 0, qpo_rms: 0.1, localized_recovery: metric(3, 3 / 32, [0.01976718017328487, 0.2502269506837947]) },
        { ...metric(24, 24 / 32, [0.5659506250777573, 0.8853839948974118]), injection_index: 1, qpo_rms: 0.25, localized_recovery: metric(16, 16 / 32, [0.318874964234164, 0.681125035765836]) },
      ],
    },
    failures: [], rng: { algorithm: 'PCG64', seed: request.seed, namespace_convention: 'Disjoint calibration, held-out null and injection streams' },
    settings: { requested, effective: { total_trials: 160, min_freq: request.min_freq, max_freq: request.max_freq } },
    warnings: ['Recorded recovery advisory.'], limitations: ['Recovery fractions describe the declared observation recipe and search, not an observed-source detection probability.'],
    provenance: { operation: 'simulate_qpo_recovery' },
    display: {
      projected: true, display_only: true, full_data_included: false, export_full_product_available: true, full_record_verified: true,
      original_bins: 4096, time_indices: [0, 1365, 2730, 4095], frequency_indices: [0, 32, 64, 112], original_frequency_bins: 113,
      original_trials: 160, original_failed_trials: 0, trial_indices: [0, 63, 64, 95, 96, 127, 128, 159],
      trajectory_matrices_included: false, trial_sampling: 'evenly_spaced_original_rows_no_aggregation',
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
