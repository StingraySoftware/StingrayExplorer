export type PulsarKind = 'pulsar_search' | 'pulsar_fold' | 'pulsar_phaseogram';
export type PulsarMethod = 'epoch_folding' | 'z2_n' | 'h_test';
export interface PulsarRequest {
  event_list_name: string;
  expected_event_list_id: string;
  output_name: string;
  /** Exact decimal seconds relative to the EventList reference MJD. */
  reference_time: string | null;
  fdot?: number;
  fddot?: number;
  nbin: number;
}
export interface PulsarFoldRequest extends PulsarRequest { frequency: number; spin_ephemeris?: string }
export interface PulsarPhaseogramRequest extends PulsarFoldRequest { nt: number; measure_arrivals?: boolean }
export interface PulsarSearchRequest extends PulsarRequest {
  refine_peak?: boolean;
  calibration?: { null_model: 'conditional_homogeneous_poisson'; simulations: number; seed: number };
  frequency_min: number;
  frequency_max: number;
  frequency_count: number;
  method: PulsarMethod;
  nharm: number;
}
export type PulsarAnalysisRequest = PulsarFoldRequest | PulsarPhaseogramRequest | PulsarSearchRequest;

export interface PulsarResultIdentity {
  name: string;
  kind: PulsarKind;
  result_id: string;
  backend_session_id: string;
}

export interface PulsarSourceIdentity { name: string; result_id: string; backend_session_id: string }
export interface PulsarFoldArrays {
  phase_edges: number[];
  phase_centers: number[];
  counts: number[];
  exposure: number[];
  rate: Array<number | null>;
  rate_error: Array<number | null>;
  valid_exposure: boolean[];
}
export interface PulsarPhaseogramArrays extends PulsarFoldArrays {
  time_edges: number[];
  time_centers: number[];
  counts_matrix: number[][];
  exposure_matrix: number[][];
  rate_matrix: Array<Array<number | null>>;
  rate_error_matrix: Array<Array<number | null>>;
  valid_exposure_matrix: boolean[][];
}
export interface PulsarSearchArrays {
  frequencies: number[];
  statistics: number[];
  phase_exposure_uniform: boolean[];
  selected_harmonics?: number[];
  local_p_values?: Array<number | null>;
  local_log_p_values?: Array<number | null>;
}
export interface PulsarCandidate {
  index: number;
  frequency: number;
  statistic: number;
  local_p_value?: number | null;
  local_log_p_value?: number | null;
  [key: string]: unknown;
}
export interface PulsarDisplay {
  export_full_product_available: boolean;
  full_record_verified: boolean;
  preview_only: boolean;
  original_frequency_count?: number;
  displayed_frequency_count?: number;
  frequency_indices?: number[];
  original_shape?: number[];
  displayed_shape?: number[];
  sampling: string;
}
interface PulsarViewBase extends PulsarResultIdentity {
  schema: string;
  full_product_schema: string;
  created_at: string;
  source_event_list: PulsarSourceIdentity;
  input_snapshot: { identity: PulsarSourceIdentity; metadata: Record<string, unknown>; source_digest: string; event_count: number; gti_count: number };
  settings: {
    requested: PulsarAnalysisRequest;
    effective: Record<string, unknown> & { reference_time: string; frequency?: number; fdot?: number; fddot?: number; nbin: number; nt?: number; method?: PulsarMethod; nharm?: number };
  };
  input_summary: Record<string, unknown>;
  inference: Record<string, unknown>;
  algorithm: unknown;
  statistic?: number;
  public_api_calls: string[];
  display: PulsarDisplay;
  warnings: string[];
  limitations: string[];
}
export interface PulsarFoldView extends PulsarViewBase { kind: 'pulsar_fold'; arrays: PulsarFoldArrays }
export type PulseArrival = { status: 'measured'; time_offset: number; time_error: number; phase: number; phase_error: number; cycle: number }
  | { status: 'no_exposure' | 'interrupted_window' | 'incomplete_phase' | 'weak_fundamental' | 'unresolved_error' | 'sparse_profile' | 'outside_row' };
export interface PulsarPhaseogramView extends PulsarViewBase { arrival_times?: PulseArrival[]; kind: 'pulsar_phaseogram'; arrays: PulsarPhaseogramArrays }
export type PeakRefinement = {
  status: 'fitted'; index: number; frequency: number; frequency_error: number | null; statistic: number;
} | { status: 'grid_edge' | 'sparse_profile' | 'underresolved_grid' | 'unbracketed' };
export interface PulsarSearchView extends PulsarViewBase { refinement?: PeakRefinement; kind: 'pulsar_search'; arrays: PulsarSearchArrays; candidates: PulsarCandidate[] }
export type PulsarView = PulsarFoldView | PulsarPhaseogramView | PulsarSearchView;
