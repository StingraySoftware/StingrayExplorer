/**
 * React hook for managing the SSE connection to the job stream.
 *
 * This hook establishes and maintains a persistent SSE connection to
 * receive real-time job updates. It handles connection lifecycle,
 * automatic reconnection on disconnect, and updates the job store.
 * It also triggers detailed notifications when jobs complete or fail,
 * including individual error notifications for batch job failures.
 */

import { useEffect, useInsertionEffect, useRef, useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useJobStore } from '@/store/jobStore';
import { formatSpanSeconds } from '@/utils/numbers';
import { useUIStore, NotificationType } from '@/store/uiStore';
import { useBackendContext } from '@/context/BackendContext';
import { jobApi } from '@/api/jobApi';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import type { Job, JobStreamEvent } from '@/types/job';

/** Reconnection delay in milliseconds */
const RECONNECT_DELAY = 5000;

/** Maximum reconnection attempts before giving up */
const MAX_RECONNECT_ATTEMPTS = 10;

/**
 * Build a detailed notification message from a completed job.
 */
export function buildCompletionMessage(job: Job): string {
  const result = job.result || {};
  const parts: string[] = [];

  // Add event count if available
  if (typeof result.event_count === 'number') {
    parts.push(`${result.event_count.toLocaleString()} events`);
  }

  // Add time range if available
  if (typeof result.time_start === 'number' && typeof result.time_end === 'number') {
    const duration = result.time_end - result.time_start;
    parts.push(`${formatSpanSeconds(duration)}s photon span`);
  }

  // The job API publishes one safe label per category. A single category
  // can represent many diagnostics. Never echo arbitrary backend text.
  if (Array.isArray(result.warnings)) {
    const labels = result.warnings.map(category => {
      switch (category) {
        case 'GTI validation reported warnings': return 'GTI warnings';
        case 'The scientific reader reported warnings': return 'Reader warnings';
        case 'Data-quality validation reported issues': return 'Data quality issues';
        default: return 'Warnings reported';
      }
    });
    parts.push(...new Set(labels));
  }

  // For batch jobs, show success/total counts
  if (job.type === 'load_batch' && typeof result.success_count === 'number') {
    const total = result.total_files || job.total_items;
    parts.push(`${result.success_count}/${total} files loaded`);
  }

  if (parts.length > 0) {
    return `${job.display_name} (${parts.join(', ')})`;
  }

  return job.display_name;
}

/**
 * Handle batch job warnings and failures by creating individual notifications.
 *
 * For batch jobs that complete with partial failures:
 * - Creates an error notification for each failed file with its specific error
 * - Optionally could surface GTI/stingray warnings from successful files
 */
export function handleBatchWarnings(
  job: Job,
  addNotification: (notification: { type: NotificationType; title: string; message: string }) => void
): void {
  const result = job.result;

  if (!result) {
    return;
  }

  const failed = result.failed;

  // Create individual error notifications for each failed file
  if (Array.isArray(failed) && failed.length > 0) {
    for (const failedFile of failed) {
      addNotification({
        type: 'error',
        title: `Failed: ${failedFile.name}`,
        message: failedFile.error || 'Unknown error occurred',
      });
    }
  }

}

/**
 * Hook to manage the job stream SSE connection.
 *
 * Should be called once at the app root level to establish and
 * maintain the connection throughout the app lifecycle.
 */
export function useJobStream(): void {
  const { isReady: backendReady, port, generation } = useBackendContext();
  const {
    setConnected,
    handleEvent,
    incrementReconnectAttempts,
    resetReconnectAttempts,
    setJobs,
  } = useJobStore.getState();
  const addNotification = useUIStore((state) => state.addNotification);
  const queryClient = useQueryClient();

  // Track if we should be connected
  const shouldConnectRef = useRef(false);

  // Track the abort controller for cleanup
  const abortControllerRef = useRef<AbortController | null>(null);

  // Track reconnection timeout
  const reconnectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Track which jobs we've already notified to avoid duplicates on reconnection
  const notifiedJobsRef = useRef<Set<string>>(new Set());
  const connectionSequenceRef = useRef(0);
  // Reconnection timers call the latest connect without referencing it
  // inside its own definition.
  const connectRef = useRef<() => Promise<void>>(async () => undefined);

  /**
   * Handle job completion/failure notifications.
   * Only triggers notifications for jobs we haven't already notified about.
   */
  const handleJobNotification = useCallback((
    event: JobStreamEvent,
    policy: { notify?: boolean; refreshQueries?: boolean } = {},
  ): boolean => {
    // Only handle completion and failure events
    if (event.type !== 'job_completed' && event.type !== 'job_failed') {
      return false;
    }

    const job = event.job;

    // Skip if we've already notified about this job
    if (notifiedJobsRef.current.has(job.id)) {
      return false;
    }

    // Mark as notified
    notifiedJobsRef.current.add(job.id);

    // Clean up old entries (keep last 100 to avoid memory leak)
    if (notifiedJobsRef.current.size > 100) {
      const entries = Array.from(notifiedJobsRef.current);
      notifiedJobsRef.current = new Set(entries.slice(-100));
    }

    if (event.type === 'job_completed') {
      // All job types load event lists, so refresh any mounted event list
      // queries (e.g. analysis page selectors). Kept inside the
      // notifiedJobsRef dedup guard so SSE reconnect replays don't
      // re-invalidate for jobs we've already processed.
      if (policy.refreshQueries !== false) void queryClient.invalidateQueries({ queryKey: EVENT_LISTS_QUERY_KEY });

      if (policy.notify !== false) {
        const message = buildCompletionMessage(job);
        addNotification({
          type: 'success',
          title: job.type === 'analysis' ? 'Analysis Finished' : 'Data Loaded',
          message,
        });

        // For batch jobs, show individual error notifications for failed files.
        if (job.type === 'load_batch') handleBatchWarnings(job, addNotification);
      }
    } else if (event.type === 'job_failed' && policy.notify !== false) {
      addNotification({
        type: 'error',
        title: job.type === 'analysis' ? 'Analysis Failed' : 'Load Failed',
        message: job.error || `Failed to load: ${job.display_name}`,
      });
    }
    return true;
  }, [addNotification, queryClient]);

  const connect = useCallback(async () => {
    if (!backendReady || !port) {
      console.log('[JobStream] Backend not ready, waiting...');
      return;
    }

    if (!shouldConnectRef.current) {
      console.log('[JobStream] Connection not requested');
      return;
    }

    // Cancel any pending reconnection
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current);
      reconnectTimeoutRef.current = null;
    }

    // Create new abort controller
    const controller = new AbortController();
    abortControllerRef.current = controller;
    const sequence = ++connectionSequenceRef.current;
    const epoch = captureBackendEpoch();
    const isCurrentConnection = (): boolean =>
      sequence === connectionSequenceRef.current &&
      shouldConnectRef.current &&
      !controller.signal.aborted &&
      isBackendEpochCurrent(epoch);

    console.log('[JobStream] Connecting to job stream...');
    let receivedInitialState = false;

    try {
      // Process events from the stream
      for await (const event of jobApi.streamJobUpdates(controller.signal)) {
        // Check if we should stop
        if (!isCurrentConnection()) {
          console.log('[JobStream] Connection aborted');
          break;
        }

        // On first event, mark as connected
        setConnected(true, null);
        resetReconnectAttempts();

        if (event.type === 'initial_state') {
          // Read this before the authoritative snapshot replaces the map.
          // Recovered completions of known active jobs retain the normal
          // notifications; historical jobs on first connection remain quiet.
          const previouslyActive = new Set(useJobStore.getState().getActiveJobs().map((job) => job.id));
          const previouslyTerminal = new Set(useJobStore.getState().getCompletedJobs().map((job) => job.id));
          handleEvent(event);
          let refreshQueries = !receivedInitialState;
          receivedInitialState = true;
          const terminalJobs = event.jobs
            .filter((job) => job.status === 'completed' || job.status === 'failed')
            .sort((first, second) => (first.completed_at ?? first.created_at).localeCompare(second.completed_at ?? second.created_at));
          for (const job of terminalJobs) {
            const recovered = handleJobNotification({
              type: job.status === 'completed' ? 'job_completed' : 'job_failed',
              timestamp: event.timestamp,
              job,
            }, { notify: previouslyActive.has(job.id), refreshQueries: false });
            if (recovered && job.status === 'completed' && !previouslyTerminal.has(job.id)) refreshQueries = true;
          }
          // One refresh reconciles even an empty first snapshot. Later
          // overflow snapshots refresh only newly recovered completions.
          if (refreshQueries) void queryClient.invalidateQueries({ queryKey: EVENT_LISTS_QUERY_KEY });
        } else {
          handleEvent(event);
          handleJobNotification(event);
        }

        // Log non-heartbeat events for debugging
        if (event.type !== 'heartbeat') {
          console.log('[JobStream] Event:', event.type);
        }
      }

      if (!isCurrentConnection()) return;
      // Stream ended normally
      console.log('[JobStream] Stream ended');
      setConnected(false, null);
    } catch (error) {
      if (!isCurrentConnection()) return;
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      console.error('[JobStream] Connection error:', errorMessage);
      setConnected(false, errorMessage);
    }

    // Schedule reconnection if we should still be connected
    const reconnectAttempts = useJobStore.getState().reconnectAttempts;
    if (isCurrentConnection() && reconnectAttempts < MAX_RECONNECT_ATTEMPTS) {
      incrementReconnectAttempts();
      const delay = RECONNECT_DELAY * Math.min(reconnectAttempts + 1, 3); // Exponential backoff up to 3x
      console.log(`[JobStream] Reconnecting in ${delay}ms (attempt ${reconnectAttempts + 1}/${MAX_RECONNECT_ATTEMPTS})`);
      reconnectTimeoutRef.current = setTimeout(() => {
        if (isCurrentConnection()) void connectRef.current();
      }, delay);
    } else if (isCurrentConnection() && reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      console.error('[JobStream] Max reconnection attempts reached, giving up');
      setConnected(false, 'Max reconnection attempts reached');
    }
  }, [
    backendReady,
    port,
    setConnected,
    handleEvent,
    handleJobNotification,
    incrementReconnectAttempts,
    resetReconnectAttempts,
    queryClient,
  ]);

  useInsertionEffect(() => {
    connectRef.current = connect;
  }, [connect]);

  const disconnect = useCallback(() => {
    shouldConnectRef.current = false;
    connectionSequenceRef.current += 1;

    // Cancel pending reconnection
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current);
      reconnectTimeoutRef.current = null;
    }

    // Abort current connection
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }

    setConnected(false, null);
    console.log('[JobStream] Disconnected');
  }, [setConnected]);

  // Connect when backend becomes ready
  useEffect(() => {
    setJobs([]);
    notifiedJobsRef.current.clear();
    resetReconnectAttempts();
    if (backendReady && port) {
      shouldConnectRef.current = true;
      connect();
    }

    return () => {
      disconnect();
    };
  }, [backendReady, port, generation, connect, disconnect, setJobs, resetReconnectAttempts]);

}

export default useJobStream;
