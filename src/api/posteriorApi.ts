import { apiClient, type ApiResponse } from './client';
import type { FittedParameter, PSDModelPreset } from './modelingApi';

export type PriorKind = 'uniform' | 'log_uniform' | 'truncated_normal' | 'truncated_cauchy';
export type PosteriorPrior = { lower: number; upper: number } & (
  | { kind: 'uniform' | 'log_uniform' }
  | { kind: 'truncated_normal' | 'truncated_cauchy'; location: number; scale: number }
);
export interface ScientificParent { name: string; result_id: string; backend_session_id: string }
export interface PosteriorFitSource {
  name: string;
  result_id: string;
  backend_session_id: string;
  parent: ScientificParent | null;
  model: PSDModelPreset;
  norm: string;
  n_bins: number;
  group_range?: [number, number];
  fourier_resolution?: number;
  parameters: FittedParameter[];
  eligible: boolean;
  reason: string | null;
  warnings: string[];
  created_at: string;
}
export interface PSDSamplingRequest {
  fit_name: string;
  expected_fit_id: string;
  output_name: string;
  priors: Record<string, PosteriorPrior>;
  walkers: number;
  warmup_steps: number;
  sample_steps: number;
  seed: number;
  predictive_draws: number;
  background: boolean;
}
export interface PosteriorSummary {
  name: string;
  mean: number;
  sd: number;
  mcse_mean: number | null;
  q025: number;
  q16: number;
  q50: number;
  q84: number;
  q975: number;
}
export interface PosteriorParameterDiagnostic {
  name: string;
  autocorrelation_time: number | null;
  effective_sample_size: number | null;
  mcse_mean: number | null;
  steps_per_tau: number | null;
  boundary_fraction: number | null;
}
export interface PosteriorDiagnostics {
  status: 'adequate' | 'insufficient';
  reliable: boolean;
  method: 'integrated_autocorrelation_time';
  per_parameter: PosteriorParameterDiagnostic[];
  acceptance_fraction: number[];
  warnings: string[];
  limitations: string[];
  rhat: null;
}
/** Bounded display copy. Full scientific chains remain in backend products. */
export interface PSDPosteriorView {
  schema: 'stingray-explorer.psd-posterior-view.v1';
  product_schema: 'stingray-explorer.psd-posterior.v1';
  name: string;
  result_id: string;
  backend_session_id: string;
  created_at: string;
  parent_fit: ScientificParent;
  source_spectrum: ScientificParent;
  model: PSDModelPreset;
  norm: string;
  m: number;
  grouping?: { bin_counts: number[]; first_fourier_bin: number; fourier_resolution: number };
  reference_frequency: number;
  parameters: FittedParameter[];
  priors: Record<string, PosteriorPrior>;
  parameter_order: string[];
  summaries: PosteriorSummary[];
  diagnostics: PosteriorDiagnostics;
  freq: number[];
  power: number[];
  predictive: {
    levels: number[];
    mean_model_quantiles: number[][];
    observed_power_quantiles: number[][];
    draws: number;
    seed: number;
  };
  posterior_samples: number[][];
  traces: { steps: number[]; walker_indices: number[]; values: number[][][] };
  correlation: number[][] | null;
  display: {
    projected: boolean;
    export_full_chain_available: boolean;
    full_chain_diagnostics_verified: boolean;
    original_bins: number;
    original_steps: number;
    original_walkers: number;
    original_draws: number;
    frequency_indices: number[];
    sample_indices: number[];
    trace_step_indices: number[];
    trace_walker_indices: number[];
  };
  settings: { requested: Record<string, unknown>; effective: Record<string, unknown> };
  rng: Record<string, unknown>;
  warnings: string[];
  provenance: Record<string, unknown>;
}
export interface StoredPosterior {
  name: string;
  result_id: string;
  backend_session_id: string;
  parent_fit: ScientificParent;
  created_at: string;
}

export const posteriorApi = {
  listFits(): Promise<ApiResponse<PosteriorFitSource[]>> {
    return apiClient.get('/api/modeling/posterior/fits');
  },
  startSampling(params: Omit<PSDSamplingRequest, 'background'>): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post('/api/modeling/sample', { ...params, background: true });
  },
  listPosteriors(): Promise<ApiResponse<StoredPosterior[]>> {
    return apiClient.get('/api/modeling/posteriors');
  },
  getPosterior(name: string, expectedResultId: string): Promise<ApiResponse<PSDPosteriorView>> {
    return apiClient.get(`/api/modeling/posteriors/${encodeURIComponent(name)}?expected_result_id=${encodeURIComponent(expectedResultId)}`);
  },
};
