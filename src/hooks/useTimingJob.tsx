import { useState } from 'react';
import { Alert, Button, Checkbox, FormControlLabel, LinearProgress, Stack, Typography } from '@mui/material';
import { useWorkspaceState } from '@/api/workspaceSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { timingApi, type TimingOperation } from '@/api/timingApi';
import type { ApiResponse } from '@/api/client';
import type { Job } from '@/types/job';

/** Keep the direct endpoint as the default. Both execution modes use the same analysis runner. */
export function useTimingJob<T>(operation: TimingOperation, running: boolean) {
  const [background, setBackground] = useWorkspaceState(`QuickLook/${operation}:background`, false);
  const [job, setJob] = useState<Job | null>(null);
  const [cancelError, setCancelError] = useState('');
  function execute(params: Record<string, unknown>, direct: () => Promise<ApiResponse<T>>) {
    setJob(null);
    setCancelError('');
    if (!background) return direct();
    const epoch = captureBackendEpoch();
    return runBackgroundAnalysis<T>(() => timingApi.startJob(operation, params), {
      onJob: (next) => {
        if (isBackendEpochCurrent(epoch)) setJob(next);
      },
    });
  }
  const cancel = async (id: string) => {
    const response = await jobApi.cancelJob(id);
    if (!response.success) setCancelError(response.message || 'Cancellation failed. Check Jobs for the latest status.');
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
          <LinearProgress variant="determinate" value={100 * job.progress} aria-label="Timing progress" />
          <Button size="small" onClick={() => void cancel(job.id)}>Cancel analysis</Button>
          {cancelError && <Alert severity="warning">{cancelError}</Alert>}
        </Stack>
      )}
    </>
  );
  return { execute, controls };
}
