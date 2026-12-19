import { useState } from 'react';
import { Alert, Button, LinearProgress, Stack, TextField, Typography } from '@mui/material';
import type { Data } from 'plotly.js';
import { useWorkspaceState } from '@/api/workspaceSession';
import { apiClient } from '@/api/client';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';
import AnalysisResultIdentity from './AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from './StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';

type Components = Record<`${'cross' | 'model' | 'residual'}_${'real' | 'imag'}`, number[]> & { freq: number[] };
interface Delay extends Components {
  delay: number;
  amplitude: number;
  relative_residual_power: number;
  norm: string;
  metadata?: { units?: Record<string, string> };
  parent_result_id: string;
  warnings: string[];
}

export function delayTraces(data: Components, part: 'real' | 'imag'): Data[] {
  return (['cross', 'model', 'residual'] as const).map((quantity, i) => ({
    type: 'scattergl', mode: quantity === 'model' ? 'lines' : 'markers',
    name: ['Observed', 'Fit', 'Residual'][i], visible: quantity === 'residual' ? 'legendonly' : true,
    x: data.freq.slice(), y: data[`${quantity}_${part}`].slice(),
  }));
}

export default function CrossDelay({ page, name, id, disabled }: {
  page: string; name: string; id: string; disabled: boolean;
}) {
  const key = 'QuickLook/' + page + '/delay:';
  const [low, setLow] = useWorkspaceState(key + 'low', '0');
  const [high, setHigh] = useWorkspaceState(key + 'high', '4');
  const [limit, setLimit] = useWorkspaceState(key + 'limit', '0.5');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const runner = useAnalysisRunner<Delay>(page + ' delay fit');
  const { result, job, running, backendAvailable, resultInputs, resultIdentity } = runner;
  const powerLabel = [result?.norm, result?.metadata?.units?.cross_real].filter(Boolean).join(', ');
  const min = parseNumber(low);
  const max = parsePositiveNumber(high);
  const duration = parsePositiveNumber(limit);
  const invalidMin = min === null || min < 0;
  const invalidMax = max === null || (!invalidMin && min >= max);
  const problem = storeAsError(output);
  const settings = { name, expected_result_id: id, minimum_frequency: min, maximum_frequency: max,
    maximum_delay: duration, ...storeAsParam(output) };
  const inputs = { operation: 'cross_delay', ...settings };
  const ready = Boolean(id) && !disabled && backendAvailable && !running && !invalidMin && !invalidMax && duration !== null && !problem;
  function fit() {
    if (!ready) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Delay>(
      () => apiClient.post<{ job_id: string }>('/api/modeling/cross-delay', { ...settings, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  return <Stack component="section" aria-label="Cross-spectrum delay fit" spacing={2}>
    <Typography variant="h6">Cross-spectrum delay fit</Typography>
    <Typography variant="body2">
      Fit one delay and a constant magnitude to both complex components. Positive delay means input 1 lags input 2.
      Choose at least three original frequencies and search up to half a segment in either direction.
    </Typography>
    <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
      <TextField size="small" label="Minimum frequency (Hz)" value={low} error={invalidMin}
        onChange={event => setLow(event.target.value)} helperText="Inclusive, zero or higher" />
      <TextField size="small" label="Maximum frequency (Hz)" value={high} error={invalidMax}
        onChange={event => setHigh(event.target.value)} helperText="Inclusive, above minimum" />
      <TextField size="small" label="Delay limit (s)" value={limit} error={duration === null}
        onChange={event => setLimit(event.target.value)} helperText="Positive, applied to both signs" />
      <TextField size="small" label="Store delay fit as (optional)" value={output} error={Boolean(problem)}
        onChange={event => setOutput(event.target.value)} helperText={problem ?? 'Include residuals for export'} />
    </Stack>
    <Button variant="outlined" disabled={!ready} onClick={fit}>Fit complex delay</Button>
    {running && <>
      <LinearProgress aria-label="Delay fit progress" />
      <Typography role="status">{job?.progress_message || 'Preparing spectrum'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel delay fit</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {runner.error && <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert>}
    {result && result.parent_result_id !== id &&
      <Alert severity="warning">This fit belongs to an earlier spectrum with ID {result.parent_result_id}.</Alert>}
    <StoredResultNotice kind="cross_delay" name={resultInputs?.output_name}
      resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={runner.resultStatus} latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} />
    {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
    {result && <>
      <Typography variant="subtitle2">
        Delay {result.delay.toPrecision(7)} s · Magnitude {result.amplitude.toPrecision(6)} ({powerLabel})
        {' '}· Residual power fraction {result.relative_residual_power.toPrecision(6)}
      </Typography>
      {(['real', 'imag'] as const).map(part => (
        <PlotlyChart key={part} workspaceKey={key + part + resultIdentity?.resultId} data={delayTraces(result, part)}
          layout={{
            xaxis: { title: { text: 'Frequency (Hz)' } },
            yaxis: { title: { text: (part === 'real' ? 'Real' : 'Imaginary') + ' cross power (' + powerLabel + ')' } },
          }} height={300} />
      ))}
    </>}
  </Stack>;
}
