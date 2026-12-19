/**
 * API functions for background job operations.
 */

import { apiClient, ApiResponse } from './client';
import type {
  Job,
  JobStreamEvent,
  NameConflictResult,
  SubmitLoadJobParams,
  SubmitBatchJobParams,
  SubmitUrlJobParams,
} from '@/types/job';

export const jobApi = {
  /**
   * Submit a single file load job.
   *
   * Returns immediately with the job ID. The actual loading happens
   * asynchronously in a background thread.
   */
  async submitLoadJob(params: SubmitLoadJobParams): Promise<ApiResponse<Job>> {
    return apiClient.post('/api/jobs/submit-load', {
      file_path: params.file_path,
      file_grant: params.file_grant,
      name: params.name,
      fmt: params.fmt || 'ogip',
      rmf_file: params.rmf_file,
      rmf_grant: params.rmf_grant,
      additional_columns: params.additional_columns,
      high_precision: params.high_precision || false,
      skip_checks: params.skip_checks || false,
      notes: params.notes,
      use_partial_loading: params.use_partial_loading || false,
      partial_mode: params.partial_mode || 'time_range',
      time_range_start: params.time_range_start,
      ...(params.time_origin ? { time_origin: params.time_origin } : {}),
      ...(params.scan_all_times ? { scan_all_times: true } : {}),
      time_range_end: params.time_range_end,
      event_start_index: params.event_start_index,
      event_count: params.event_count,
    });
  },

  /**
   * Submit a batch load job for multiple files.
   *
   * Returns immediately with the job ID. The actual loading happens
   * asynchronously in a background thread.
   */
  async submitBatchJob(params: SubmitBatchJobParams): Promise<ApiResponse<Job>> {
    return apiClient.post('/api/jobs/submit-batch', {
      files: params.files,
      use_same_settings: params.use_same_settings ?? true,
      shared_fmt: params.shared_fmt || 'ogip',
      shared_rmf_file: params.shared_rmf_file,
      shared_rmf_grant: params.shared_rmf_grant,
      shared_additional_columns: params.shared_additional_columns,
      shared_high_precision: params.shared_high_precision || false,
      shared_skip_checks: params.shared_skip_checks || false,
      shared_use_partial_loading: params.shared_use_partial_loading || false,
      shared_partial_mode: params.shared_partial_mode || 'time_range',
      ...(params.shared_time_origin ? { shared_time_origin: params.shared_time_origin } : {}),
      shared_time_range_start: params.shared_time_range_start,
      shared_time_range_end: params.shared_time_range_end,
      shared_event_start_index: params.shared_event_start_index,
      shared_event_count: params.shared_event_count,
    });
  },

  /**
   * Submit a URL download and load job.
   *
   * Returns immediately with the job ID. The actual download and loading
   * happens asynchronously in a background thread.
   */
  async submitUrlJob(params: SubmitUrlJobParams): Promise<ApiResponse<Job>> {
    return apiClient.post('/api/jobs/submit-url', {
      url: params.url,
      name: params.name,
      fmt: params.fmt || 'ogip',
      rmf_file: params.rmf_file,
      rmf_grant: params.rmf_grant,
      additional_columns: params.additional_columns,
      high_precision: params.high_precision || false,
      skip_checks: params.skip_checks || false,
      notes: params.notes,
    });
  },

  /**
   * List all jobs.
   *
   * @param includeCompleted - Include completed/failed/cancelled jobs
   * @param limit - Maximum number of jobs to return
   */
  async listJobs(
    includeCompleted: boolean = true,
    limit: number = 50
  ): Promise<ApiResponse<Job[]>> {
    return apiClient.get(
      `/api/jobs/?include_completed=${includeCompleted}&limit=${limit}`
    );
  },

  /**
   * Get all active (pending or running) jobs.
   */
  async getActiveJobs(): Promise<ApiResponse<Job[]>> {
    return apiClient.get('/api/jobs/active');
  },

  /**
   * Get a specific job by ID.
   */
  async getJob(jobId: string): Promise<ApiResponse<Job>> {
    return apiClient.get(`/api/jobs/${jobId}`);
  },

  /** Full response of a completed analysis job (the same as a direct request). */
  async getJobResult<T>(jobId: string): Promise<ApiResponse<T>> {
    return apiClient.get(`/api/jobs/${jobId}/result`);
  },

  /** Partial (preview) results published by an analysis job so far. */
  async getJobPartials<T>(jobId: string): Promise<ApiResponse<T[]>> {
    return apiClient.get(`/api/jobs/${jobId}/partials`);
  },

  /** Request cancellation of a pending or running job. */
  async cancelJob(jobId: string): Promise<ApiResponse<void>> {
    return apiClient.post(`/api/jobs/${jobId}/cancel`);
  },

  /**
   * Check if a name conflicts with existing data or pending jobs.
   */
  async checkNameConflict(name: string): Promise<ApiResponse<NameConflictResult>> {
    return apiClient.post('/api/jobs/check-name', { name });
  },

  /**
   * Clear finished jobs, optionally restricted to the displayed selection.
   */
  async clearCompletedJobs(ids?: string[]): Promise<ApiResponse<{ cleared_count: number; cleared_ids: string[] }>> {
    if (ids?.length === 0) {
      return { success: true, data: { cleared_count: 0, cleared_ids: [] }, message: 'No jobs selected', error: null };
    }
    const query = ids ? '?' + new URLSearchParams(ids.map(id => ['job_id', id])).toString() : '';
    return apiClient.delete('/api/jobs/completed' + query);
  },

  /**
   * Create an SSE stream for job updates.
   *
   * This function returns an async generator that yields JobStreamEvent
   * objects as jobs are created, updated, and completed.
   *
   * @yields JobStreamEvent - Events for job updates
   */
  async *streamJobUpdates(signal?: AbortSignal): AsyncGenerator<JobStreamEvent, void, unknown> {
    yield* apiClient.stream<JobStreamEvent>('/api/jobs/stream', signal);
  },
};

export default jobApi;
