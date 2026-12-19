/**
 * API functions for Lightcurve operations
 */

import { apiClient, ApiResponse } from './client';
import type { EventSelection } from './selectionApi';

// Types
export interface LightcurveData {
  name: string;
  time: number[];
  counts: number[];
  dt: number;
  n_bins: number;
  result_id?: string;
  backend_session_id?: string;
  inputs?: unknown[];
  parameters?: Record<string, unknown>;
  provenance?: { original_parameters?: Record<string, unknown> };
  warnings?: string[];
  plot_stride?: number;
  /** Accepted count before display decimation, when exposure flags exclude bins. */
  n_accepted?: number;
  plot_exposure_accepted?: boolean[];
  /** A rejected exposure between two adjacent displayed points. */
  plot_gap_before?: boolean[];
  time_range?: [number, number];
  count_rate_mean?: number;
  count_stats?: {
    mean: number;
    std: number;
    min: number;
    max: number;
  };
}

export interface LightcurveSummary {
  name: string;
  n_bins: number;
  dt: number;
  time_range: [number, number];
  result_id?: string;
}

/** A light-curve table found in a FITS file. */
export interface LightcurveFileTable {
  index: number;
  name: string;
  rate_columns: string[];
  n_rows: number;
  n_bands: number;
  /** Present when rate columns have different vector lengths. */
  bands_by_column?: Record<string, number>;
  timeunit: string | null;
  has_mjdref: boolean;
  has_fracexp?: boolean;
  telescope: string | null;
  instrument: string | null;
}

function curveEndpoint(name: string, expectedId?: string, maxPoints?: number): string {
  const params = new URLSearchParams();
  if (maxPoints !== undefined) params.set('max_points', String(maxPoints));
  if (expectedId) params.set('expected_result_id', expectedId);
  // Preserve old labels which cannot survive URL path normalization or
  // percent-decoding before route matching. Ordinary paths stay unchanged.
  if (!name || name.includes('/') || name === '.' || name === '..') {
    params.set('name', name);
    return `/api/lightcurve/stored/curve?${params}`;
  }
  return `/api/lightcurve/${encodeURIComponent(name)}${params.size ? '?' + params : ''}`;
}

// API functions
export const lightcurveApi = {
  /** List the light-curve tables in a natively selected FITS file. */
  async inspectFile(params: {
    file_path: string;
    file_grant: string;
  }): Promise<ApiResponse<{ tables: LightcurveFileTable[] }>> {
    return apiClient.post('/api/lightcurve/inspect-file', params);
  },

  /** Store a light curve read from a natively selected mission FITS file. */
  async loadFromFile(params: {
    file_path: string;
    file_grant: string;
    output_name: string;
    hdu?: number;
    rate_column?: string;
    band?: number;
    mjdref?: number;
    fracexp_limit?: number;
  }): Promise<ApiResponse<LightcurveData>> {
    return apiClient.post('/api/lightcurve/from-file', params);
  },

  /**
   * Create a Lightcurve from an EventList
   */
  async createFromEventList(params: {
    event_list_name: string;
    expected_dataset_id?: string;
    selection?: EventSelection | null;
    dt: number;
    output_name: string;
    gti?: number[][];
    max_points?: number;
  }): Promise<ApiResponse<LightcurveData>> {
    return apiClient.post('/api/lightcurve/from-event-list', {
      event_list_name: params.event_list_name,
      ...(params.expected_dataset_id ? { expected_dataset_id: params.expected_dataset_id } : {}),
      selection: params.selection ?? undefined,
      dt: params.dt,
      output_name: params.output_name,
      gti: params.gti,
      max_points: params.max_points,
    });
  },

  /**
   * Create a Lightcurve from arrays
   */
  async createFromArrays(params: {
    times: number[];
    counts: number[];
    dt: number;
    output_name: string;
  }): Promise<ApiResponse<LightcurveData>> {
    return apiClient.post('/api/lightcurve/from-arrays', params);
  },

  /**
   * Rebin a lightcurve
   */
  async rebin(params: {
    name: string;
    rebin_factor: number;
    output_name: string;
    max_points?: number;
    expected_result_id?: string;
  }): Promise<ApiResponse<LightcurveData>> {
    return apiClient.post('/api/lightcurve/rebin', {
      name: params.name,
      rebin_factor: params.rebin_factor,
      output_name: params.output_name,
      max_points: params.max_points,
      expected_result_id: params.expected_result_id,
    });
  },

  /**
   * Get lightcurve data for plotting
   */
  async getLightcurveData(
    name: string,
    maxPoints?: number,
    expectedId?: string
  ): Promise<ApiResponse<LightcurveData>> {
    return apiClient.get(curveEndpoint(name, expectedId, maxPoints));
  },

  /**
   * List all loaded lightcurves
   */
  async listLightcurves(): Promise<ApiResponse<LightcurveSummary[]>> {
    return apiClient.get('/api/lightcurve/');
  },

  /**
   * Delete a lightcurve from state
   */
  async deleteLightcurve(name: string, expectedId?: string): Promise<ApiResponse<{ name: string }>> {
    return apiClient.delete(curveEndpoint(name, expectedId));
  },
};

export default lightcurveApi;
