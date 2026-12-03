import { apiClient, type ApiResponse } from './client';
import type { FittedParameter, PSDFitResult, PSDModelPreset } from './modelingApi';
import type { PosteriorDiagnostics, ScientificParent } from './posteriorApi';

export interface AssessmentFitInput {
  name: string;
  result_id: string;
  backend_session_id: string;
  parent: ScientificParent | null;
  model: PSDModelPreset;
  norm: string;
  m: number | null;
  n_bins: number;
  frequency_range: number[] | null;
  parameters: FittedParameter[];
  eligible: boolean;
  reason: string | null;
  warnings: string[];
  created_at: string;
}
export interface AssessmentPosteriorInput {
  name: string;
  result_id: string;
  backend_session_id: string;
  parent_fit: ScientificParent;
  source_spectrum: ScientificParent;
  model: PSDModelPreset;
  diagnostics: PosteriorDiagnostics;
  eligible: boolean;
  reason: string | null;
  warnings: string[];
  created_at: string;
}
export interface AssessmentInputs {
  fits: AssessmentFitInput[];
  posteriors: AssessmentPosteriorInput[];
}
export interface PSDAssessmentRequest {
  null_fit_name: string;
  expected_null_fit_id: string;
  alternative_fit_name: string;
  expected_alternative_fit_id: string;
  posterior_name: string;
  expected_posterior_id: string;
  output_name: string;
  simulations: number;
  seed: number;
  max_iterations: number;
  starts: number;
  background: boolean;
}

export interface AssessmentTail {
  observed: number;
  exceedances: number;
  successful_trials: number;
  failed_trials: number;
  total_trials: number;
  estimate: number | null;
  interval: [number, number];
  confidence: number;
  method: 'clopper_pearson_with_unknown_failures';
  status: 'complete' | 'incomplete';
  resolution: number;
}
export interface AssessmentObservedFit {
  parameters: FittedParameter[];
  statistics: PSDFitResult['statistics'];
  convergence: PSDFitResult['convergence'];
  model_power: number[];
}

/** Bounded presentation record; full trial arrays are retained by the backend. */
export interface PSDAssessmentView {
  schema: 'stingray-explorer.psd-assessment-view.v1';
  product_schema: 'stingray-explorer.psd-assessment.v1';
  name: string;
  result_id: string;
  backend_session_id: string;
  created_at: string;
  null_fit: ScientificParent;
  alternative_fit: ScientificParent;
  null_posterior: ScientificParent;
  source_spectrum: ScientificParent;
  norm: string;
  m: number;
  status: 'complete' | 'incomplete';
  freq: number[];
  power: number[];
  observed: {
    null_fit: AssessmentObservedFit;
    alternative_fit: AssessmentObservedFit;
    lrt: number;
    highest_outlier: number;
    highest_outlier_frequency: number;
    highest_outlier_index: number;
  };
  trials: {
    index: number[];
    posterior_draw_index: number[];
    success: boolean[];
    null_log_likelihood: number[];
    alternative_log_likelihood: number[];
    lrt: number[];
    highest_outlier: number[];
    highest_outlier_frequency: number[];
    null_parameters: number[][];
    alternative_parameters: number[][];
    simulated_parameters: number[][];
  };
  tail: { lrt: AssessmentTail; highest_outlier: AssessmentTail };
  failures?: Array<{ index: number; stage: string; message: string }>;
  protocol: Record<string, unknown>;
  rng: Record<string, unknown>;
  limitations: string[];
  settings: { requested: Record<string, unknown>; effective: Record<string, unknown> };
  warnings: string[];
  provenance: Record<string, unknown>;
  display: {
    projected: boolean;
    export_full_trials_available: boolean;
    full_calibration_verified: boolean;
    original_bins: number;
    original_trials: number;
    original_failed_trials?: number;
    frequency_indices: number[];
    trial_indices: number[];
  };
}

export interface StoredAssessment {
  name: string;
  result_id: string;
  backend_session_id: string;
  created_at: string;
  null_fit: ScientificParent;
  alternative_fit: ScientificParent;
  null_posterior: ScientificParent;
  source_spectrum: ScientificParent;
  status: 'complete' | 'incomplete';
}

export const assessmentApi = {
  listInputs(): Promise<ApiResponse<AssessmentInputs>> {
    return apiClient.get('/api/modeling/assessment/inputs');
  },
  startAssessment(params: Omit<PSDAssessmentRequest, 'background'>): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post('/api/modeling/assess', { ...params, background: true });
  },
  listAssessments(): Promise<ApiResponse<StoredAssessment[]>> {
    return apiClient.get('/api/modeling/assessments');
  },
  getAssessment(name: string, expectedResultId: string): Promise<ApiResponse<PSDAssessmentView>> {
    return apiClient.get(`/api/modeling/assessments/${encodeURIComponent(name)}?expected_result_id=${encodeURIComponent(expectedResultId)}`);
  },
};
