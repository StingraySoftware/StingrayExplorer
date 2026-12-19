/**
 * API functions for timing analysis operations
 */

import { apiClient, ApiResponse } from './client';
import type { EventSelection } from './selectionApi';

// Types
export interface BispectrumData {
  name: string | null;
  freq: number[];
  lags: number[];
  bispec_mag: number[][];
  bispec_phase: number[][];
  maxlag: number;
  scale: string;
  window: string;
  dt?: number;
  requested_dt?: number;
  warnings?: string[];
  provenance?: Record<string, unknown>;
}

export interface PowerColorsData {
  name: string | null;
  power_colors: Record<string, Array<number | null>>;
  time: number[];
  freq_ranges: Record<string, [number, number]>;
  band_order: string[];
  band_variance_errors: Record<string, Array<number | null>>;
  pc1: Array<number | null>;
  pc1_err: Array<number | null>;
  pc2: Array<number | null>;
  pc2_err: Array<number | null>;
  /**
   * Heil et al. (2015) hue in degrees on [0, 360): Stingray's
   * hue_from_power_color(PC1, PC2) about `hue_center`. Absent from results
   * computed before hue support; null where the colours are null.
   */
  hue?: Array<number | null>;
  hue_err?: Array<number | null>;
  /** Fractional rms over the union of the four bands (0.0039–16 Hz when canonical). */
  total_rms?: Array<number | null>;
  total_rms_err?: Array<number | null>;
  /** Linear (PC1, PC2) reference point of the hue. */
  hue_center?: [number, number];
  total_rms_bands_contiguous?: boolean;
  valid_segments: boolean[];
  band_bin_counts: Record<string, number>;
  normalization: 'frac';
  variance_unit: string;
  /** Mean Poisson level; integration uses the per-segment levels below. */
  poisson_power: number;
  poisson_power_by_segment: number[];
  segment_count_rates: number[];
  common_mean_count_rate: number;
  normalization_reference: string;
  dt: number;
  segment_size: number;
  df: number;
  detection_sigma: number;
  warnings: string[];
  metadata: Record<string, unknown>;
  provenance: {
    input_source: { kind: string; name: string };
    parameters: Record<string, unknown>;
    [key: string]: unknown;
  };
}

/** Averaged segments (with lag errors) or one cross spectrum (no errors). */
export type CrossSpectrumType = 'averaged' | 'single';

export interface TimeLagsData {
  warnings?: string[];
  name: string | null;
  freq: number[];
  time_lags: Array<number | null>;
  time_lags_err?: Array<number | null> | null;
  /** Argument of the cross spectrum in radians; absent in older snapshots. */
  phase_lags?: Array<number | null>;
  phase_lags_err?: Array<number | null> | null;
  spectrum_type?: CrossSpectrumType;
  n_segments?: number | null;
  lag_error_method?: string;
  freq_range: [number, number] | null;
}

export interface CoherenceData {
  warnings?: string[];
  name: string | null;
  freq: number[];
  coherence: Array<number | null>;
  coherence_err?: Array<number | null> | null;
  segment_size?: number;
  n_segments?: number | null;
  /** Vaughan & Nowak (1997) intrinsic coherence; null when unavailable. */
  intrinsic_coherence?: Array<number | null> | null;
  intrinsic_coherence_err?: Array<number | null> | null;
  /** Why intrinsic coherence is unavailable on this Stingray release. */
  intrinsic_coherence_unavailable?: string | null;
  intrinsic_adjust_bias?: boolean;
}

// API functions
export type TimingOperation = 'bispectrum' | 'power-colors' | 'time-lags' | 'coherence';

export const timingApi = {
  startJob(operation: TimingOperation, params: Record<string, unknown>): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post(`/api/timing/${operation}`, { ...params, background: true });
  },

  /**
   * Create a bispectrum from an EventList
   */
  async createBispectrum(params: {
    event_list_name: string;
    expected_dataset_id?: string;
    selection?: EventSelection | null;
    dt: number;
    maxlag?: number;
    scale?: string;
    window?: string;
    output_name?: string;
  }): Promise<ApiResponse<BispectrumData>> {
    return apiClient.post('/api/timing/bispectrum', {
      event_list_name: params.event_list_name,
      ...(params.expected_dataset_id ? { expected_dataset_id: params.expected_dataset_id } : {}),
      selection: params.selection ?? undefined,
      dt: params.dt,
      maxlag: params.maxlag || 25,
      scale: params.scale || 'unbiased',
      window: params.window || 'uniform',
      output_name: params.output_name,
    });
  },

  /**
   * Calculate power colors from frequency bands
   */
  async calculatePowerColors(params: {
    event_list_name: string;
    expected_dataset_id?: string;
    selection?: EventSelection | null;
    dt: number;
    segment_size: number;
    freq_ranges: Record<string, [number, number]>;
    output_name?: string;
  }): Promise<ApiResponse<PowerColorsData>> {
    return apiClient.post('/api/timing/power-colors', {
      event_list_name: params.event_list_name,
      ...(params.expected_dataset_id ? { expected_dataset_id: params.expected_dataset_id } : {}),
      selection: params.selection ?? undefined,
      dt: params.dt,
      segment_size: params.segment_size,
      freq_ranges: params.freq_ranges,
      output_name: params.output_name,
    });
  },

  /**
   * Calculate time lags between two event lists
   */
  async calculateTimeLags(params: {
    event_list_1_name: string;
    event_list_2_name: string;
    selection_1?: EventSelection | null;
    selection_2?: EventSelection | null;
    expected_dataset_ids?: [string, string];
    dt: number;
    /** Required for averaged spectra; ignored for a single cross spectrum. */
    segment_size?: number;
    freq_range?: [number, number];
    output_name?: string;
    spectrum_type?: CrossSpectrumType;
  }): Promise<ApiResponse<TimeLagsData>> {
    return apiClient.post('/api/timing/time-lags', {
      event_list_1_name: params.event_list_1_name,
      event_list_2_name: params.event_list_2_name,
      selection_1: params.selection_1 ?? undefined,
      selection_2: params.selection_2 ?? undefined,
      expected_dataset_ids: params.expected_dataset_ids,
      dt: params.dt,
      segment_size: params.segment_size,
      freq_range: params.freq_range,
      output_name: params.output_name,
      spectrum_type: params.spectrum_type ?? 'averaged',
    });
  },

  /**
   * Calculate coherence between two event lists
   */
  async calculateCoherence(params: {
    event_list_1_name: string;
    event_list_2_name: string;
    selection_1?: EventSelection | null;
    selection_2?: EventSelection | null;
    expected_dataset_ids?: [string, string];
    dt: number;
    segment_size: number;
    output_name?: string;
    intrinsic_adjust_bias?: boolean;
  }): Promise<ApiResponse<CoherenceData>> {
    return apiClient.post('/api/timing/coherence', {
      event_list_1_name: params.event_list_1_name,
      event_list_2_name: params.event_list_2_name,
      selection_1: params.selection_1 ?? undefined,
      selection_2: params.selection_2 ?? undefined,
      expected_dataset_ids: params.expected_dataset_ids,
      dt: params.dt,
      segment_size: params.segment_size,
      output_name: params.output_name,
      intrinsic_adjust_bias: params.intrinsic_adjust_bias ?? false,
    });
  },
};

export default timingApi;
