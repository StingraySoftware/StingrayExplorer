/**
 * API functions for spectrum operations
 */

import { apiClient, ApiResponse } from './client';
import type { EventSelection } from './selectionApi';

// Types
export interface PowerSpectrumData {
  name: string | null;
  freq: number[];
  power: Array<number | null>;
  power_phase?: Array<number | null> | null;
  metadata?: { units?: { freq?: string; power?: string; power_phase?: string } };
  norm?: string;
  n_freq: number;
  df?: number | number[];
  frequency_bin_width?: number[];
  freq_range?: [number, number];
  segment_size?: number;
  n_segments?: number;
  result_id?: string;
  backend_session_id?: string;
  operation?: string;
  inputs?: unknown[];
  parameters?: Record<string, unknown>;
  provenance?: Record<string, unknown>;
  warnings?: string[];
  created_at?: string;
  /** True when this spectrum, or one it was derived from, had its white noise removed. */
  white_noise_subtracted?: boolean;
}

export type PowerNorm = 'leahy' | 'frac' | 'abs' | 'none';

export interface WhiteNoiseLevelData {
  name: string;
  result_id: string;
  norm: PowerNorm;
  level: number;
  mean_rate: number;
  n_photons: number;
  white_noise_subtracted: boolean;
  assumption: string;
}

export type BandRmsNoise = 'poisson' | 'custom' | 'none';

export interface BandRmsData {
  name: string;
  result_id: string;
  norm: PowerNorm;
  band: [number, number];
  n_bins: number;
  /** Fractional rms; null when the band holds no power above the noise. */
  rms: number | null;
  rms_err: number | null;
  rms_bin_policy?: 'whole_bins_with_centers_in_band';
  integrated_power: number | null;
  integrated_power_err: number | null;
  integration_bin_policy?: 'clip_bins_to_band_edges';
  noise: BandRmsNoise;
  white_noise_level: number;
  white_noise_subtracted: boolean;
  stingray_version: string;
}

export interface SignificantPowerRow {
  index: number;
  frequency: number;
  /** Power in the spectrum's own normalisation. */
  power: number | null;
  leahy_power: number | null;
  m: number | null;
  /** Underflows to 0 for very strong powers; log_p_value keeps the significance. */
  p_value: number | null;
  /** Natural logarithm of the p-value. */
  log_p_value: number | null;
  sigma: number | null;
}

export interface SignificantPowersData {
  name: string;
  result_id: string;
  norm: PowerNorm;
  converted_to_leahy: boolean;
  threshold: number;
  trial_correction: boolean;
  n_trials: number;
  p_value_scope: 'post-trial' | 'single-trial';
  n_bins: number;
  m: number | null;
  n_significant: number;
  /** The most significant powers first, capped at max_rows. */
  rows: SignificantPowerRow[];
  /** Leahy power at the threshold; null when m varies between bins. */
  detection_level: number | null;
  detection_level_in_norm: number | null;
  assumption: string;
  stingray_version: string;
}

export interface ModulationUpperLimitData {
  name: string;
  result_id: string;
  norm: PowerNorm;
  band: [number | null, number | null];
  confidence: number;
  peak_frequency: number;
  peak_power: number | null;
  peak_leahy_power: number;
  m: number;
  n_photons_per_segment: number;
  nyq_ratio: number;
  /** Null when this Stingray release's solver did not converge. */
  signal_power_upper_limit: number | null;
  amplitude_upper_limit: number | null;
  pulsed_fraction_upper_limit: number | null;
  stingray_version: string;
}

export interface DynamicalDisplayProjection {
  version: 1;
  method: 'identity' | 'finite_mean';
  full_shape: [number, number];
  display_shape: [number, number];
  max_shape: [number, number];
  frequency_index_edges: number[];
  time_index_edges: number[];
  /** First and last source bin centers; these are not exposure bounds. */
  frequency_ranges: Array<[number, number]>;
  time_ranges: Array<[number, number]>;
  axis_range_meaning: string;
  nonfinite_policy: 'omit_from_display_mean';
  omitted_nonfinite: number;
  time_gap_count: number;
  time_groups_crossing_gaps: number[];
  full_resolution_preserved: true;
}

export interface DynamicalPowerSpectrumData {
  name: string | null;
  freq: number[];
  time: number[];
  dyn_ps: Array<Array<number | null>>;
  norm: string;
  segment_size: number;
  shape: [number, number];
  /** Display-only averaging; shape continues to describe the scientific matrix. */
  display_projection?: DynamicalDisplayProjection;
  result_id?: string;
  backend_session_id?: string;
  inputs?: unknown[];
  parameters?: Record<string, unknown>;
  warnings?: string[];
}

export interface SpectrumSummary {
  name: string;
  type: string;
  n_freq: number | null;
  result_id?: string;
  backend_session_id?: string;
}

// API functions
export type SpectrumOperation = 'power-spectrum' | 'averaged-power-spectrum' |
  'cross-spectrum' | 'averaged-cross-spectrum';

export const spectrumApi = {
  startJob(operation: SpectrumOperation, params: Record<string, unknown>): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post(`/api/spectrum/${operation}`, { ...params, background: true });
  },

  /**
   * Create a power spectrum from an EventList
   */
  async createPowerSpectrum(params: {
    /** Exactly one of event_list_name (binned at dt) or lightcurve_name. */
    event_list_name?: string;
    expected_dataset_id?: string;
    lightcurve_name?: string;
    expected_lightcurve_id?: string;
    selection?: EventSelection | null;
    dt?: number;
    norm?: string;
    output_name?: string;
  }): Promise<ApiResponse<PowerSpectrumData>> {
    return apiClient.post('/api/spectrum/power-spectrum', {
      event_list_name: params.event_list_name,
      expected_dataset_id: params.expected_dataset_id,
      lightcurve_name: params.lightcurve_name,
      expected_lightcurve_id: params.expected_lightcurve_id,
      selection: params.selection ?? undefined,
      dt: params.dt,
      norm: params.norm || 'leahy',
      output_name: params.output_name,
    });
  },

  /**
   * Create an averaged power spectrum from an EventList
   */
  async createAveragedPowerSpectrum(params: {
    /** Exactly one of event_list_name (binned at dt) or lightcurve_name. */
    event_list_name?: string;
    expected_dataset_id?: string;
    lightcurve_name?: string;
    expected_lightcurve_id?: string;
    selection?: EventSelection | null;
    dt?: number;
    segment_size: number;
    stream_segments?: boolean;
    norm?: string;
    output_name?: string;
  }): Promise<ApiResponse<PowerSpectrumData>> {
    return apiClient.post('/api/spectrum/averaged-power-spectrum', {
      event_list_name: params.event_list_name,
      expected_dataset_id: params.expected_dataset_id,
      lightcurve_name: params.lightcurve_name,
      expected_lightcurve_id: params.expected_lightcurve_id,
      selection: params.selection ?? undefined,
      dt: params.dt,
      segment_size: params.segment_size,
      ...(params.stream_segments ? { stream_segments: true } : {}),
      norm: params.norm || 'leahy',
      output_name: params.output_name,
    });
  },

  /**
   * Create a cross spectrum from two EventLists
   */
  async createCrossSpectrum(params: {
    event_list_1_name: string;
    event_list_2_name: string;
    expected_dataset_ids?: [string, string];
    selection_1?: EventSelection | null;
    selection_2?: EventSelection | null;
    dt: number;
    norm?: string;
    output_name?: string;
  }): Promise<ApiResponse<PowerSpectrumData>> {
    return apiClient.post('/api/spectrum/cross-spectrum', {
      event_list_1_name: params.event_list_1_name,
      event_list_2_name: params.event_list_2_name,
      expected_dataset_ids: params.expected_dataset_ids,
      selection_1: params.selection_1 ?? undefined,
      selection_2: params.selection_2 ?? undefined,
      dt: params.dt,
      norm: params.norm || 'leahy',
      output_name: params.output_name,
    });
  },

  /**
   * Create an averaged cross spectrum from two EventLists
   */
  async createAveragedCrossSpectrum(params: {
    event_list_1_name: string;
    event_list_2_name: string;
    expected_dataset_ids?: [string, string];
    selection_1?: EventSelection | null;
    selection_2?: EventSelection | null;
    dt: number;
    segment_size: number;
    norm?: string;
    output_name?: string;
  }): Promise<ApiResponse<PowerSpectrumData>> {
    return apiClient.post('/api/spectrum/averaged-cross-spectrum', {
      event_list_1_name: params.event_list_1_name,
      event_list_2_name: params.event_list_2_name,
      expected_dataset_ids: params.expected_dataset_ids,
      selection_1: params.selection_1 ?? undefined,
      selection_2: params.selection_2 ?? undefined,
      dt: params.dt,
      segment_size: params.segment_size,
      norm: params.norm || 'leahy',
      output_name: params.output_name,
    });
  },

  /**
   * Create a dynamical power spectrum from an EventList
   */
  async createDynamicalPowerSpectrum(params: {
    event_list_name: string;
    expected_dataset_id?: string;
    selection?: EventSelection | null;
    dt: number;
    segment_size: number;
    norm?: string;
    output_name?: string;
  }): Promise<ApiResponse<DynamicalPowerSpectrumData>> {
    return apiClient.post('/api/spectrum/dynamical-power-spectrum', {
      event_list_name: params.event_list_name,
      expected_dataset_id: params.expected_dataset_id,
      selection: params.selection ?? undefined,
      dt: params.dt,
      segment_size: params.segment_size,
      norm: params.norm || 'leahy',
      output_name: params.output_name,
    });
  },

  /** Start the same calculation as a cancellable background job. */
  async startDynamicalPowerSpectrumJob(params: {
    event_list_name: string;
    expected_dataset_id?: string;
    selection?: EventSelection | null;
    dt: number;
    segment_size: number;
    norm?: string;
    output_name?: string;
  }): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post('/api/spectrum/dynamical-power-spectrum', {
      event_list_name: params.event_list_name,
      expected_dataset_id: params.expected_dataset_id,
      selection: params.selection ?? undefined,
      dt: params.dt,
      segment_size: params.segment_size,
      norm: params.norm || 'leahy',
      output_name: params.output_name,
      background: true,
    });
  },

  /**
   * Rebin a spectrum
   */
  async rebinSpectrum(params: {
    name: string;
    rebin_factor: number;
    log?: boolean;
    output_name?: string;
    expected_result_id?: string;
  }): Promise<ApiResponse<PowerSpectrumData>> {
    return apiClient.post('/api/spectrum/rebin', {
      name: params.name,
      rebin_factor: params.rebin_factor,
      log: params.log || false,
      output_name: params.output_name,
      expected_result_id: params.expected_result_id,
    });
  },

  /**
   * Store a power spectrum in another normalisation
   */
  async renormalizeSpectrum(params: {
    name: string;
    norm: PowerNorm;
    output_name: string;
    expected_result_id?: string;
  }): Promise<ApiResponse<PowerSpectrumData>> {
    return apiClient.post('/api/spectrum/renormalize', params);
  },

  /**
   * The ideal Poisson white-noise level of a stored power spectrum
   */
  async whiteNoiseLevel(params: {
    name: string;
    expected_result_id?: string;
  }): Promise<ApiResponse<WhiteNoiseLevelData>> {
    return apiClient.post('/api/spectrum/white-noise-level', params);
  },

  /**
   * Store a power spectrum with its white noise removed; omit level for ideal Poisson noise
   */
  async subtractWhiteNoise(params: {
    name: string;
    output_name: string;
    level?: number;
    expected_result_id?: string;
  }): Promise<ApiResponse<PowerSpectrumData>> {
    return apiClient.post('/api/spectrum/subtract-white-noise', params);
  },

  /**
   * Fractional rms and integrated power between two frequencies
   */
  async bandRms(params: {
    name: string;
    min_freq: number;
    max_freq: number;
    noise?: BandRmsNoise;
    noise_level?: number;
    expected_result_id?: string;
  }): Promise<ApiResponse<BandRmsData>> {
    return apiClient.post('/api/spectrum/band-rms', params);
  },

  async significantPowers(params: {
    name: string;
    threshold: number;
    trial_correction: boolean;
    max_rows?: number;
    expected_result_id?: string;
  }): Promise<ApiResponse<SignificantPowersData>> {
    return apiClient.post('/api/spectrum/significant-powers', params);
  },

  async modulationUpperLimit(params: {
    name: string;
    min_freq?: number;
    max_freq?: number;
    confidence: number;
    expected_result_id?: string;
  }): Promise<ApiResponse<ModulationUpperLimitData>> {
    return apiClient.post('/api/spectrum/modulation-upper-limit', params);
  },

  /**
   * List all loaded spectra
   */
  async listSpectra(): Promise<ApiResponse<SpectrumSummary[]>> {
    return apiClient.get('/api/spectrum/');
  },

  /**
   * Delete a spectrum from state
   */
  async deleteSpectrum(name: string, expectedId?: string): Promise<ApiResponse<{ name: string }>> {
    const query = expectedId ? `?expected_result_id=${encodeURIComponent(expectedId)}` : '';
    return apiClient.delete(`/api/spectrum/${encodeURIComponent(name)}${query}`);
  },
};

export default spectrumApi;
