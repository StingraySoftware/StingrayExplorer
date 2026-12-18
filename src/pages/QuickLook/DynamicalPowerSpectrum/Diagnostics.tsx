import { useState } from 'react';
import { Alert, Button, Divider, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import type { Data } from 'plotly.js';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { jobApi } from '@/api/jobApi';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { useWorkspaceState } from '@/api/workspaceSession';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { parseNumber } from '@/utils/numbers';
import { parsePositiveInteger } from '@/utils/utilityInputs';

const methods = {
  rebin: 'Rebin time and frequency',
  ridge: 'Track peak frequency',
  shift_add: 'Shift and add',
  band_rms: 'Fractional rms by segment',
};
type Method = keyof typeof methods;
type Diagnostic = {
  warnings: string[];
  norm: string;
  parent_result_id: string;
  df: number;
  window_duration: number;
} & (
  | { method: 'ridge' | 'rebin'; time: number[]; freq: number[]; power: number[] }
  | { method: 'shift_add'; frequency_offset: number[]; power: number[] }
  | { method: 'band_rms'; time: number[]; rms: (number | null)[]; variance: number[] }
);

const prefix = 'QuickLook/DynamicalDiagnostics:';

function DiagnosticChart({ data, identity }: { data: Diagnostic; identity?: string | null }) {
  const offset = data.method === 'shift_add';
  const rms = data.method === 'band_rms';
  const trace: Data = {
    type: 'scattergl', mode: offset ? 'lines+markers' : 'markers',
    x: offset ? data.frequency_offset.slice() : data.time.slice(),
    y: offset ? data.power.slice() : rms ? data.rms.slice() : data.freq.slice(),
    ...(!offset && !rms && { marker: {
      color: data.power.slice(), colorscale: 'Viridis', showscale: true,
      colorbar: { title: { text: data.norm + ' power' } }, symbol: data.method === 'rebin' ? 'square' : 'circle',
    } }),
  };
  return <>
    <Typography variant="subtitle2">{methods[data.method]} · {data.df.toPrecision(5)} Hz bins
      · {data.window_duration.toPrecision(5)} s windows</Typography>
    {rms && data.rms.every(value => value === null)
      ? <Alert severity="warning">No segment has a defined rms. Inspect the signed variances in the export.</Alert>
      : <PlotlyChart workspaceKey={prefix + identity} data={[trace]} layout={{
        xaxis: { title: { text: offset ? 'Frequency offset from peak (Hz)' : 'Time (s)' } },
        yaxis: { title: { text: offset ? data.norm + ' power' : rms ? 'Fractional rms' : 'Frequency (Hz)' } },
      }} />}
  </>;
}

export default function Diagnostics({ name, id, disabled }: { name: string; id: string; disabled: boolean }) {
  const [method, setMethod] = useWorkspaceState<Method>(prefix + 'method', 'ridge');
  const [minimum, setMinimum] = useWorkspaceState(prefix + 'minimum', '');
  const [maximum, setMaximum] = useWorkspaceState(prefix + 'maximum', '');
  const [time, setTime] = useWorkspaceState(prefix + 'time', '2');
  const [frequency, setFrequency] = useWorkspaceState(prefix + 'frequency', '2');
  const [width, setWidth] = useWorkspaceState(prefix + 'width', '2');
  const [noise, setNoise] = useWorkspaceState(prefix + 'noise', '0');
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [cancelError, setCancelError] = useState('');
  const { result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    runWithProgress, job, backendAvailable } = useAnalysisRunner<Diagnostic>('Dynamical diagnostic');
  const low = parseNumber(minimum);
  const high = parseNumber(maximum);
  const tf = parsePositiveInteger(time);
  const ff = parsePositiveInteger(frequency);
  const half = parsePositiveInteger(width);
  const density = parseNumber(noise);
  const badWidth = !half || half > 8192;
  const badNoise = density === null || density < 0;
  const badRange = low === null || low < 0 || high === null || high <= low;
  const invalid = method === 'rebin' ? !tf || !ff :
    badRange || (method === 'band_rms' && badNoise) || (method === 'shift_add' && badWidth);
  const problem = storeAsError(output);
  const enabled = !disabled && backendAvailable && !running && !problem && !invalid;
  const settings = { spectrum_name: name, expected_result_id: id, method, ...storeAsParam(output),
    ...(method === 'rebin' ? { time_factor: tf, frequency_factor: ff } : { freq_min: low, freq_max: high }),
    ...(method === 'shift_add' ? { half_width: half } : {}),
    ...(method === 'band_rms' ? { noise_density: density } : {}),
  };
  const inputs = { operation: 'dynamical_diagnostic', ...settings };
  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<Diagnostic>(
      () => apiClient.post<{ job_id: string }>('/api/spectrum/dynamical-diagnostic', { ...settings, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }

  return <Stack spacing={2} component="section" aria-label="Dynamical diagnostics">
    <Divider />
    <Typography variant="h6">Dynamical diagnostics</Typography>
    <Typography variant="body2">Use the full stored matrix from {name}. Up to 65,536 output rows.</Typography>
    <TextField select size="small" label="Diagnostic" value={method}
      onChange={event => setMethod(event.target.value as Method)}>
      {Object.entries(methods).map(([key, title]) => <MenuItem key={key} value={key}>{title}</MenuItem>)}
    </TextField>
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
      {method === 'rebin' ? <>
        <TextField label="Time grouping" size="small" value={time} onChange={e => setTime(e.target.value)}
          helperText="Whole consecutive segments per group" error={!tf} />
        <TextField label="Frequency grouping" size="small" value={frequency} onChange={e => setFrequency(e.target.value)}
          helperText="Whole frequency bins per group" error={!ff} />
      </> : <>
        <TextField label="Band start (Hz)" size="small" value={minimum} onChange={e => setMinimum(e.target.value)}
          error={minimum !== '' && (low === null || low < 0)} />
        <TextField label="Band end (Hz)" size="small" value={maximum} onChange={e => setMaximum(e.target.value)}
          error={maximum !== '' && badRange} />
        {method === 'shift_add' && <TextField label="Bins either side of peak" size="small" value={width}
          onChange={e => setWidth(e.target.value)} error={badWidth} helperText="1–8,192 complete bins" />}
        {method === 'band_rms' && <TextField label="Fractional noise density (1/Hz)" size="small" value={noise}
          onChange={e => setNoise(e.target.value)} error={badNoise} helperText="0 includes all noise" />}
      </>}
    </Stack>
    <Typography variant="body2">{method === 'rebin' ? 'Average complete groups within each continuous run.'
      : method === 'band_rms' ? 'Integrate over the exact band edges using the common mean.'
        : 'Pick the strongest sampled frequency in each segment. The lowest frequency wins a tie.'}</Typography>
    <TextField label="Store diagnostic as (optional)" size="small" value={output} onChange={e => setOutput(e.target.value)}
      error={Boolean(problem)} helperText={problem ?? 'Name this table to export its full numerical values.'} />
    <Button variant="outlined" disabled={!enabled} onClick={compute}>Compute diagnostic</Button>
    {running && <>
      <LinearProgress aria-label="Diagnostic progress" />
      <Typography role="status">{job?.progress_message || 'Preparing spectrum'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel diagnostic</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    {result && result.parent_result_id !== id &&
      <Alert severity="warning">This diagnostic belongs to an earlier spectrum. Its original source ID is {result.parent_result_id}.</Alert>}
    <StoredResultNotice name={resultInputs?.output_name} resultId={resultIdentity?.resultId}
      kind="dynamical_diagnostic" stale={resultStale} backendAvailable={backendAvailable} />
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result?.warnings.map((warning, index) => <Alert severity="warning" key={index}>{warning}</Alert>)}
    {result && <DiagnosticChart data={result} identity={resultIdentity?.resultId} />}
  </Stack>;
}
