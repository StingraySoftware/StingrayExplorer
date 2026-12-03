import type { FitParameterInput } from '@/api/modelingApi';
import type { ScientificParent } from '@/api/posteriorApi';

export interface ObservationRecipe {
  duration: number;
  dt: number;
  mean_rate: number;
  red_rms: number;
  red_timescale: number;
  qpo_rms: number;
  qpo_frequency: number;
  qpo_fwhm: number;
  segment_size: number;
  gti: number[][] | null;
  generate_events: boolean;
}

export interface GenerateObservationRequest {
  output_name: string;
  recipe: ObservationRecipe;
  seed: number;
  background: boolean;
}

export interface InjectionRecoveryRequest {
  observation_name: string;
  expected_observation_id: string;
  output_name: string;
  calibration_trials: number;
  null_trials: number;
  injection_trials: number;
  injection_rms: number[];
  alpha: number;
  localization_tolerance_hz: number | null;
  min_freq: number;
  max_freq: number;
  parameters: Record<string, FitParameterInput>;
  seed: number;
  max_iterations: number;
  starts: number;
  background: boolean;
}

export interface ObservationInput extends ScientificParent {
  created_at: string;
  recipe: { requested: ObservationRecipe; effective: ObservationRecipe & Record<string, unknown> };
  native_outputs: Record<string, ScientificParent | null>;
  psd: { status: 'available' | 'unavailable'; reason: string | null; m: number | null; df: number | null; norm: string | null; segments_used: number | null; n_bins: number };
  eligible: boolean;
  reason: string | null;
  warnings: string[];
}

export interface SimulatorResultIdentity extends ScientificParent {
  created_at: string;
  warnings: string[];
  limitations: string[];
  settings: { requested: Record<string, unknown>; effective: Record<string, unknown> };
  provenance: Record<string, unknown>;
}

export interface SimulatorPSD {
  freq: number[];
  power: number[];
  m: number;
  norm: string;
  df: number;
  dt: number;
  n: number;
  segment_size: number;
  segment_bins: number;
  segments_used: number;
  warnings: string[];
}

export interface SimulatorDisplay {
  projected: true;
  display_only: boolean;
  full_data_included: boolean;
  export_full_product_available: boolean;
  full_record_verified: boolean;
  original_bins: number;
  time_indices: number[];
}

export interface SimulatedObservationView extends SimulatorResultIdentity {
  schema: 'stingray-explorer.simulated-observation-view.v1';
  product_schema: 'stingray-explorer.simulated-observation.v1';
  status: 'generated';
  recipe: { requested: ObservationRecipe; effective: ObservationRecipe & Record<string, unknown> };
  time: number[];
  latent_rate: number[];
  counts: number[];
  observed_mask: boolean[];
  gti: number[][];
  diagnostics: {
    expected_full_photons: number;
    expected_observed_photons: number;
    realized_full_counts: number;
    realized_observed_counts: number;
    observed_bins: number;
    [field: string]: unknown;
  };
  psd: { status: 'available' | 'unavailable'; reason: string | null; data: SimulatorPSD | null };
  native_outputs: Record<string, ScientificParent | null>;
  rng: Record<string, unknown>;
  display: SimulatorDisplay & {
    psd_frequency_indices: number[];
    original_psd_bins: number;
    original_events: number;
    event_times_included: boolean;
    bin_sampling: string;
  };
}

export interface RecoveryMetric {
  detections: number;
  valid_trials: number;
  unknown_trials: number;
  total_trials: number;
  estimate: number | null;
  interval: [number, number];
  confidence: number;
  method: 'clopper_pearson_with_unknown_outcomes';
  status: 'complete' | 'incomplete';
}

export interface RecoveryThreshold {
  status: 'available' | 'unavailable';
  alpha: number;
  calibration_trials: number;
  successful_trials: number;
  failed_trials: number;
  rank: number;
  value: number | null;
  comparison: 'strict_greater_than';
  exchangeability_bound: number | null;
  method: 'finite_upper_rank_v1';
  reason: string | null;
}

export interface InjectionRecoveryView extends SimulatorResultIdentity {
  schema: 'stingray-explorer.qpo-recovery-view.v1';
  product_schema: 'stingray-explorer.qpo-recovery.v1';
  status: 'complete' | 'incomplete';
  parent_observation: ScientificParent;
  recipe: { requested: ObservationRecipe; effective: ObservationRecipe & Record<string, unknown> };
  protocol: Record<string, unknown>;
  effective_injection_rms: number[];
  axes: { time: number[]; observed_mask: boolean[]; gti: number[][]; freq: number[] };
  trials: {
    index: number[];
    role: number[];
    injection_index: number[];
    trial_index: number[];
    qpo_rms: number[];
    success: boolean[];
    generation_success: boolean[];
    m: number[];
    null_log_likelihood: number[];
    alternative_log_likelihood: number[];
    lrt: number[];
    detected: boolean[];
    decision_valid: boolean[];
    localized: boolean[];
    fitted_centroid_offset_hz: number[];
  };
  threshold: RecoveryThreshold;
  metrics: {
    heldout_null: RecoveryMetric;
    injected: Array<RecoveryMetric & { injection_index: number; qpo_rms: number; localized_recovery: RecoveryMetric }>;
  };
  failures: Array<{ index: number; stage: string; message: string }>;
  rng: Record<string, unknown>;
  display: SimulatorDisplay & {
    original_frequency_bins: number;
    frequency_indices: number[];
    original_trials: number;
    original_failed_trials: number;
    trial_indices: number[];
    trajectory_matrices_included: false;
    trial_sampling: 'evenly_spaced_original_rows_no_aggregation';
  };
}
