/**
 * API functions for correlation analysis operations (auto-correlation / cross-correlation)
 */

import { apiClient, ApiResponse } from './client';
import type { EventSelection } from './selectionApi';

// Types

/**
 * Shared response shape for both /api/correlation/auto-correlation and
 * /api/correlation/cross-correlation.
 *
 * Sign convention (cross-correlation only): time_shift > 0 means the first
 * event list lags the second; time_shift < 0 means the first list leads.
 * A unique auto-correlation peak has zero lag. Either endpoint omits the
 * shift (null) if the maximum is numerically unresolved or values are nonfinite.
 *
 * dt is the bin size actually used, which is always the dt requested: both
 * endpoints bin onto their own grid rather than going through
 * EventList.to_lc, which would snap dt to the instrument time resolution.
 */
export interface CorrelationData {
  time_lags: Array<number | null>;
  corr: Array<number | null>;
  time_shift: number | null;
  dt: number;
  n: number;
  mode: string;
  norm: string;
  warnings: string[];
}

export interface StoredCorrelationData extends CorrelationData {
  kind: 'auto_correlation' | 'cross_correlation';
  name: string;
  result_id: string;
  backend_session_id: string;
  source_names: string[];
  source_ids: string[];
  source_bands: Array<{ unit: 'PI' | 'keV'; bounds: [number, number] } | null>;
  source_filters?: Array<Pick<EventSelection, 'detector_ids' | 'time_intervals' | 'gti'>>;
  interval?: [number, number] | null;
}

// API functions
export const correlationApi = {
  inspectStored(name: string, id: string): Promise<ApiResponse<StoredCorrelationData>> {
    return apiClient.post('/api/correlation/stored', { name, expected_result_id: id });
  },

  /**
   * Compute the auto-correlation of a single event list.
   */
  async autoCorrelation(params: {
    event_list_name: string;
    expected_dataset_id?: string;
    selection?: EventSelection | null;
    /** Also store the result under this name (General I/O, projects). */
    output_name?: string | null;
    dt: number;
    mode?: string;
    norm?: string;
  }): Promise<ApiResponse<CorrelationData>> {
    return apiClient.post('/api/correlation/auto-correlation', {
      event_list_name: params.event_list_name,
      ...(params.expected_dataset_id ? { expected_dataset_id: params.expected_dataset_id } : {}),
      selection: params.selection ?? undefined,
      ...(params.output_name ? { output_name: params.output_name } : {}),
      dt: params.dt,
      mode: params.mode ?? 'same',
      norm: params.norm ?? 'none',
    });
  },

  /**
   * Compute the cross-correlation between two event lists.
   */
  async crossCorrelation(params: {
    event_list_1_name: string;
    event_list_2_name: string;
    expected_dataset_ids?: [string, string];
    selection_1?: EventSelection | null;
    selection_2?: EventSelection | null;
    /** Also store the result under this name (General I/O, projects). */
    output_name?: string | null;
    dt: number;
    mode?: string;
    norm?: string;
  }): Promise<ApiResponse<CorrelationData>> {
    return apiClient.post('/api/correlation/cross-correlation', {
      event_list_1_name: params.event_list_1_name,
      event_list_2_name: params.event_list_2_name,
      ...(params.expected_dataset_ids ? { expected_dataset_ids: params.expected_dataset_ids } : {}),
      selection_1: params.selection_1 ?? undefined,
      selection_2: params.selection_2 ?? undefined,
      ...(params.output_name ? { output_name: params.output_name } : {}),
      dt: params.dt,
      mode: params.mode ?? 'same',
      norm: params.norm ?? 'none',
    });
  },
};

export default correlationApi;
