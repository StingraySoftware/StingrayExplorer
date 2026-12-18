import { useState } from 'react';
import { Alert, Button, Card, CardContent, LinearProgress, Stack, TextField, Typography } from '@mui/material';
import type { Data } from 'plotly.js';
import { useWorkspaceState } from '@/api/workspaceSession';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { parsePositiveNumber } from '@/utils/numbers';

const prefix = 'QuickLook/PowerSpectrum/gti:';
interface Periodogram {
  freq: number[];
  power: number[];
  window_leahy: number[];
  probe_frequency?: number;
  sampled_response?: number[];
  continuous_response?: number[];
  retained: boolean[];
  threshold: number;
  n_flagged: number;
  n_observed: number;
  n_grid: number;
  norm: string;
  warnings: string[];
}

export function powerTraces(data: Pick<Periodogram, 'freq' | 'power' | 'retained'>): Data[] {
  return [
    { type: 'scattergl', mode: 'lines+markers', name: 'Retained', connectgaps: false, x: data.freq,
      y: data.power.map((power, i) => data.retained[i] ? power : null), marker: { size: 4 } },
    { type: 'scattergl', mode: 'markers', name: 'Window flag', x: data.freq,
      y: data.power.map((power, i) => data.retained[i] ? null : power), marker: { symbol: 'x', color: '#e67c00' } },
  ];
}

function GtiPlot({ data, id }: { data: Periodogram; id: string }) {
  const xaxis = { title: { text: 'Frequency (Hz)' } };
  return <>
    <Typography variant="body2">
      {data.n_observed} of {data.n_grid} bins observed · {data.n_flagged} of {data.freq.length} frequencies flagged
    </Typography>
    <PlotlyChart workspaceKey={prefix + id + ':power'} data={powerTraces(data)}
      layout={{ xaxis, yaxis: { title: { text: 'Corrected power (' + data.norm + ')' } } }} />
    <PlotlyChart workspaceKey={prefix + id + ':window'} data={[
      { type: 'scattergl', mode: 'lines+markers', name: 'Window', x: data.freq, y: data.window_leahy, marker: { size: 3 } },
      { type: 'scatter', mode: 'lines', name: 'Threshold', x: [data.freq[0], data.freq[data.freq.length - 1]],
        y: [data.threshold, data.threshold], line: { dash: 'dash' } },
    ]} layout={{ xaxis, yaxis: { title: { text: 'Window power (Leahy)' } } }} />
    {data.probe_frequency !== undefined && data.sampled_response && data.continuous_response && <>
      <Typography variant="subtitle2">Sampling response at {data.probe_frequency} Hz</Typography>
      <Typography variant="body2">
        A unit complex sinusoid sampled on these bins shows how gaps redistribute power.
        Both responses subtract their observed mean. The observed powers and flags stay unchanged.
      </Typography>
      <PlotlyChart workspaceKey={prefix + id + ':response'} data={[
        { type: 'scattergl', mode: 'lines+markers', name: 'Observed intervals',
          x: data.freq.slice(), y: data.sampled_response.slice(), marker: { size: 3 } },
        { type: 'scatter', mode: 'lines', name: 'Uninterrupted grid',
          x: data.freq.slice(), y: data.continuous_response.slice(), line: { dash: 'dash' } },
      ]} layout={{ xaxis, yaxis: { title: { text: 'Squared relative amplitude' } } }} />
    </>}
  </>;
}

export default function GtiPeriodogram({ name, id, norm }: { name: string; id: string; norm: string }) {
  const runner = useAnalysisRunner<Periodogram>('GTI-corrected periodogram');
  const { job, result, resultIdentity, resultStatus, resultInputs, error, running, backendAvailable } = runner;
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [sigma, setSigma] = useWorkspaceState(prefix + 'sigma', '3');
  const [probe, setProbe] = useWorkspaceState(prefix + 'probe', '');
  const [cancelError, setCancelError] = useState('');
  const problem = storeAsError(output);
  const level = parsePositiveNumber(sigma);
  const frequency = parsePositiveNumber(probe);
  const badProbe = probe.trim() !== '' && frequency === null;
  const invalid = level === null || level > 12;
  const settings = { name, expected_result_id: id, norm, sigma: level,
    ...(frequency === null ? {} : { probe_frequency: frequency }), ...storeAsParam(output) };
  const ready = name && id && backendAvailable && !running && !problem && !invalid && !badProbe;
  function compute() {
    if (!ready) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Periodogram>(
      () => apiClient.post<{ job_id: string }>('/api/spectrum/gti-periodogram', { ...settings, background: true }),
      { onJob }
    ), settings);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  return <Card variant="outlined" component="section" aria-label="GTI-corrected periodogram" sx={{ mb: 2 }}>
    <CardContent><Stack spacing={2}>
      <Typography variant="h6">GTI-corrected periodogram</Typography>
      <Typography variant="body2">
        Use the selected Poisson light curve and normalization. Fill internal gaps with the observed mean on a
        separate grid of up to 131,072 bins. Window flags identify possible sampling artifacts.
      </Typography>
      <TextField label="Window threshold (σ)" size="small" value={sigma} error={invalid}
        onChange={event => setSigma(event.target.value)} helperText="Choose a value above 0 and up to 12. Higher values flag fewer frequencies." />
      <TextField label="Probe frequency (Hz, optional)" size="small" value={probe} error={badProbe}
        onChange={event => setProbe(event.target.value)}
        helperText="Choose a positive frequency below Nyquist to compare sampling with and without gaps." />
      <TextField label="Store periodogram as (optional)" size="small" value={output}
        onChange={event => setOutput(event.target.value)} error={Boolean(problem)}
        helperText={problem ?? 'Include all powers, errors and window flags in General I/O export.'} />
      <Button variant="outlined" onClick={compute} disabled={!ready}>Compute GTI periodogram</Button>
      {running && <>
        <LinearProgress aria-label="Periodogram progress" />
        <Typography role="status">{job?.progress_message || 'Preparing light curve'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel periodogram</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="gti_periodogram" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
      {result && <GtiPlot data={result} id={resultIdentity?.resultId ?? 'plot'} />}
    </Stack></CardContent>
  </Card>;
}
