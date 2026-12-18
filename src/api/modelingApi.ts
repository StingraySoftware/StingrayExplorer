import { apiClient, type ApiResponse } from './client';

export type PSDModelPreset = 'constant' | 'power_law_constant' | 'power_law_lorentzian_constant'
  | `components_${'flat' | 'power' | 'bend' | 'cutoff'}_${0 | 1 | 2 | 3 | 4}`;
export interface PSDSource {
  name: string;
  result_id: string | null;
  backend_session_id: string | null;
  kind: string;
  norm: string | null;
  n_bins: number;
  frequency_range: [number, number] | null;
  averages: number | null;
  eligible: boolean;
  grouped_parent_id?: string;
  group_range?: [number, number];
  reason: string | null;
  warnings: string[];
}
export interface FitParameterInput {
  value: number;
  lower: number;
  upper: number;
  fixed: boolean;
}
export interface PSDFitRequest {
  name: string;
  expected_result_id: string;
  grouped_parent_id?: string;
  output_name: string;
  model: PSDModelPreset;
  parameters: Record<string, FitParameterInput>;
  min_freq: number;
  max_freq: number;
  max_iterations: number;
  starts: number;
  background: boolean;
}
export interface FittedParameter {
  name: string;
  value: number;
  initial_value: number;
  lower: number;
  upper: number;
  fixed: boolean;
  standard_error: number | null;
  at_bound: boolean;
}
export interface PSDFitResult {
  schema: string;
  name: string;
  result_id: string;
  backend_session_id: string;
  created_at: string;
  parent: { name: string; result_id: string; backend_session_id: string };
  model: PSDModelPreset;
  norm: string;
  reference_frequency: number;
  parameter_convention: unknown;
  freq: number[];
  power: number[];
  m: number[] | number;
  grouping?: { bin_counts: number[]; first_fourier_bin: number; fourier_resolution: number };
  model_power: number[];
  ratio: Array<number | null>;
  components: Record<string, number[]>;
  parameters: FittedParameter[];
  statistics: {
    log_likelihood: number;
    negative_log_likelihood: number;
    deviance: number;
    saturated_deviance: number;
    aic: number;
    bic: number;
    n_bins: number;
    n_free: number;
  };
  convergence: {
    success: boolean;
    status: number | string;
    message: string;
    iterations: number;
    evaluations: number;
    selected_start: number;
    starts_attempted: number;
    starts_converged: number;
    gradient_norm: number | null;
  };
  uncertainty: {
    method: string;
    status: 'available' | 'unavailable' | 'fixed';
    parameter_order: string[];
    covariance: number[][] | null;
    correlation: number[][] | null;
    condition_number: number | null;
    limitations: string[];
  };
  settings: { requested: Record<string, unknown>; effective: Record<string, unknown> };
  warnings: string[];
  provenance: Record<string, unknown>;
}

export const modelingApi = {
  listSpectra(): Promise<ApiResponse<PSDSource[]>> {
    return apiClient.get('/api/modeling/spectra');
  },
  getFit(name: string, expectedResultId: string): Promise<ApiResponse<PSDFitResult>> {
    return apiClient.get(`/api/modeling/fits/${encodeURIComponent(name)}?expected_result_id=${encodeURIComponent(expectedResultId)}`);
  },
  startFit(params: Omit<PSDFitRequest, 'background'>): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post('/api/modeling/fit', { ...params, background: true });
  },
  fit(params: Omit<PSDFitRequest, 'background'>): Promise<ApiResponse<PSDFitResult>> {
    return apiClient.post('/api/modeling/fit', { ...params, background: false });
  },
};
