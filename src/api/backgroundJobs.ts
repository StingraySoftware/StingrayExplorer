import { apiClient, ApiResponse } from './client';
import { jobApi } from './jobApi';
import { captureBackendEpoch, isBackendEpochCurrent } from './backendEpoch';
import type { Job } from '@/types/job';

export type EventAnalysisPath =
  | 'correlation/auto-correlation' | 'correlation/cross-correlation'
  | 'deadtime/pds-correction' | 'deadtime/fad-correction'
  | 'varenergy/rms-spectrum' | 'varenergy/lag-spectrum' | 'varenergy/excess-variance'
  | 'varenergy/variable-energy-spectrum' | 'varenergy/color-evolution'
  | 'varenergy/covariance-spectrum' | 'varenergy/avg-covariance-spectrum';

export function startEventJob(path: EventAnalysisPath, params: Record<string, unknown>): Promise<ApiResponse<{ job_id: string }>> {
  return apiClient.post(`/api/${path}`, { ...params, background: true });
}

export interface BackgroundRunHandlers<P> {
  /** Every polled job record, for progress display. */
  onJob?: (job: Job) => void;
  /** The newest partial (preview) result whenever a new one is published. */
  onPartial?: (partial: P) => void;
}

/** The message of the response a cancelled background analysis resolves with. */
export const BACKGROUND_CANCELLED_MESSAGE = 'The background analysis was cancelled';

// An SSE completion can precede both the start response and the poll that
// reads the full result. History cleanup must not discard that response.
const pendingResults = new Set<string>();
let starting = 0;
export function isAwaitingAnalysisResult(id: string): boolean {
  return starting > 0 || pendingResults.has(id);
}

const POLL_MS = 400;
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Start a background analysis job and resolve with its final response, which
 * is the same response a direct request returns. Cancellation resolves with
 * an unsuccessful response; use jobApi.cancelJob with the reported job id.
 */
export async function runBackgroundAnalysis<T, P = unknown>(
  start: () => Promise<ApiResponse<{ job_id: string }>>,
  handlers: BackgroundRunHandlers<P> = {}
): Promise<ApiResponse<T>> {
  const epoch = captureBackendEpoch();
  starting++;
  let started;
  try {
    started = await start();
  } finally {
    starting--;
  }
  if (!started.success || !started.data) {
    return { ...started, data: null } as ApiResponse<T>;
  }
  const jobId = started.data.job_id;
  pendingResults.add(jobId);
  try {
    return await pollAnalysis<T, P>(jobId, handlers, epoch);
  } finally {
    pendingResults.delete(jobId);
  }
}

async function pollAnalysis<T, P>(
  jobId: string, handlers: BackgroundRunHandlers<P>, epoch: ReturnType<typeof captureBackendEpoch>,
): Promise<ApiResponse<T>> {
  const obsolete = (): ApiResponse<T> => ({
    success: false, data: null, error: 'backend_session_changed',
    message: 'The backend changed during this analysis. Refresh the inputs and try again.',
  });
  let seenPartials = 0;
  for (;;) {
    if (!isBackendEpochCurrent(epoch)) return obsolete();
    const polled = await jobApi.getJob(jobId);
    if (!isBackendEpochCurrent(epoch)) return obsolete();
    if (!polled.success || !polled.data) {
      return { success: false, data: null, message: polled.message, error: polled.error } as ApiResponse<T>;
    }
    const job = polled.data;
    handlers.onJob?.(job);
    if (!isBackendEpochCurrent(epoch)) return obsolete();
    if ((job.partial_count ?? 0) > seenPartials && handlers.onPartial) {
      const partials = await jobApi.getJobPartials<P>(jobId);
      if (!isBackendEpochCurrent(epoch)) return obsolete();
      if (partials.success && partials.data && partials.data.length > 0) {
        seenPartials = partials.data.length;
        handlers.onPartial(partials.data[partials.data.length - 1]);
      }
    }
    if (!isBackendEpochCurrent(epoch)) return obsolete();
    if (job.status === 'completed') return jobApi.getJobResult<T>(jobId);
    if (job.status === 'failed') {
      const message = job.error ?? 'The background analysis failed';
      return { success: false, data: null, message, error: message } as ApiResponse<T>;
    }
    if (job.status === 'cancelled') {
      const message = BACKGROUND_CANCELLED_MESSAGE;
      return { success: false, data: null, message, error: message } as ApiResponse<T>;
    }
    await sleep(POLL_MS);
  }
}
