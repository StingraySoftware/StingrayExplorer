import { useState } from 'react';
import { Alert, Button, Checkbox, FormControlLabel, LinearProgress, Stack, Typography } from '@mui/material';
import { useWorkspaceState } from '@/api/workspaceSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { runBackgroundAnalysis, startEventJob, type EventAnalysisPath } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { timingApi, type TimingOperation } from '@/api/timingApi';
import { apiClient, type ApiResponse } from '@/api/client';
import type { AnalysisProgress } from '@/api/projectResults';
import { spectrumApi, type SpectrumOperation } from '@/api/spectrumApi';

/** Keep the direct endpoint as the default. Both execution modes use the same analysis runner. */
export function useTimingJob<T>(operation: TimingOperation, running: boolean, job?: AnalysisProgress) {
  return useQuickLookJob<T>(operation, running, job, 'Timing', (params) => timingApi.startJob(operation, params));
}

export function useSpectrumJob<T>(operation: SpectrumOperation, running: boolean, job?: AnalysisProgress) {
  return useQuickLookJob<T>(operation, running, job, 'Spectrum', (params) => spectrumApi.startJob(operation, params));
}

export function useEventJob<T>(path: EventAnalysisPath, running: boolean, job?: AnalysisProgress) {
  return useQuickLookJob<T>(path, running, job, 'Analysis', (params) => startEventJob(path, params));
}

function useQuickLookJob<T>(
  operation: TimingOperation | SpectrumOperation | EventAnalysisPath, running: boolean, job: AnalysisProgress | undefined,
  label: string, start: (params: Record<string, unknown>) => Promise<ApiResponse<{ job_id: string }>>,
) {
  const [background, setBackground] = useWorkspaceState(`QuickLook/${operation}:background`, false);
  const [cancelError, setCancelError] = useState<{ id: string; message: string } | null>(null);
  function execute(params: Record<string, unknown>, direct: () => Promise<ApiResponse<T>>, submit = start) {
    return (onJob: (job: AnalysisProgress) => void) => {
      setCancelError(null);
      if (!background) return direct();
      return runBackgroundAnalysis<T>(() => submit(params), { onJob });
    };
  }

  const cancel = async (id: string) => {
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(id);
    if (!response.success && isBackendEpochCurrent(epoch)) {
      setCancelError({ id, message: response.message || 'Cancellation failed. Check Jobs for the latest status.' });
    }
  };
  const controls = (
    <>
      <FormControlLabel
        control={<Checkbox checked={background} disabled={running} onChange={(event) => setBackground(event.target.checked)} />}
        label="Run as a cancellable background job"
      />
      {running && background && job && ['pending', 'running'].includes(job.status) && (
        <Stack spacing={1} role="status">
          <Typography variant="caption">{job.progress_message || job.status}</Typography>
          <LinearProgress variant="determinate" value={100 * job.progress} aria-label={label + ' progress'} />
          <Button size="small" onClick={() => void cancel(job.id)}>Cancel analysis</Button>
          {cancelError?.id === job.id && <Alert severity="warning">{cancelError.message}</Alert>}
        </Stack>
      )}
    </>
  );
  function executeCurvePair(params: Record<string, unknown>) {
    const endpoint = '/api/spectrum/lightcurve-pair';
    return execute(params, () => apiClient.post<T>(endpoint, params),
      body => apiClient.post<{ job_id: string }>(endpoint, { ...body, background: true }));
  }
  return { execute, executeCurvePair, controls };
}
