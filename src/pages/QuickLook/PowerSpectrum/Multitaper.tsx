import { useState } from 'react';
import { Accordion, AccordionDetails, AccordionSummary, Alert, Button, FormControlLabel,
  LinearProgress, MenuItem, Stack, Switch, TextField, Typography } from '@mui/material';
import ExpandMore from '@mui/icons-material/ExpandMore';
import { apiClient } from '@/api/client';
import { useWorkspaceState } from '@/api/workspaceSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';

const prefix = 'QuickLook/PowerSpectrum/multitaper:';
const units = { leahy: 'Leahy', none: 'counts²', abs: '(counts/s)²/Hz', frac: 'fractional rms²/Hz' };
interface MultitaperResult {
  freq: number[];
  power: number[];
  power_err: number[];
  log_power_variance: number[];
  eigvals: number[];
  adaptive: boolean;
  n: number;
  nw: number;
  norm: keyof typeof units;
  half_bandwidth_hz: number;
  df: number;
  rebin_factor?: number;
  dropped_frequency_bins?: number;
  warnings: string[];
}

function TaperPlots({ data, id }: { data: MultitaperResult; id: string }) {
  const xaxis = { title: { text: 'Frequency (Hz)' } };
  const grouped = (data.rebin_factor ?? 1) > 1;
  const mode = data.freq.length === 1 ? 'markers' : 'lines';
  const varianceLabel = grouped ? 'Mean variance of ln(power)' : 'Variance of ln(power)';
  return <>
    <Typography variant="body2">
      {data.n} bins · {data.eigvals.length} tapers · NW {data.nw} · {data.adaptive ? 'Adaptive' : 'Fixed'} weights
      {' · '}Half-bandwidth {data.half_bandwidth_hz.toPrecision(5)} Hz
    </Typography>
    {grouped && <Typography variant="body2">
      {data.freq.length} groups of {data.rebin_factor} frequencies · Width {data.df.toPrecision(5)} Hz
      {' · '}{data.dropped_frequency_bins} trailing bins omitted
    </Typography>}
    <PlotlyChart workspaceKey={prefix + id + ':power'} data={[{
      type: 'scattergl', mode, name: 'Multitaper power', x: data.freq.slice(), y: data.power.slice(),
    }]} layout={{ xaxis, yaxis: { title: { text: 'Power (' + units[data.norm] + ')' } } }} />
    <PlotlyChart workspaceKey={prefix + id + ':variance'} data={[{
      type: 'scattergl', mode, name: grouped ? 'Mean jackknife variance' : 'Jackknife variance',
      x: data.freq.slice(), y: data.log_power_variance.slice(),
    }]} layout={{ xaxis, yaxis: { title: { text: varianceLabel } } }} />
  </>;
}

export default function Multitaper({ name, id, norm }: { name: string; id: string; norm: string }) {
  const runner = useAnalysisRunner<MultitaperResult>('Multitaper spectrum');
  const { job, result, resultIdentity, resultStatus, resultInputs, error, running, backendAvailable } = runner;
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [nw, setNw] = useWorkspaceState(prefix + 'nw', 4);
  const [adaptive, setAdaptive] = useWorkspaceState(prefix + 'adaptive', false);
  const [factorText, setFactorText] = useWorkspaceState(prefix + 'rebinFactor', '1');
  const [cancelError, setCancelError] = useState('');
  const problem = storeAsError(output);
  const factor = Number(factorText);
  const validFactor = Number.isInteger(factor) && factor >= 1 && factor <= 32767;
  const settings = { name, expected_result_id: id, norm, nw, adaptive,
    ...(factor === 1 ? {} : { rebin_factor: validFactor ? factor : null }), ...storeAsParam(output) };
  const ready = name && id && backendAvailable && !running && !problem && validFactor;
  function compute() {
    if (!ready) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<MultitaperResult>(
      () => apiClient.post<{ job_id: string }>('/api/spectrum/multitaper', { ...settings, background: true }),
      { onJob }
    ), settings);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  return <Accordion variant="outlined" defaultExpanded={running || !!result} disableGutters sx={{ mb: 2 }}>
    <AccordionSummary expandIcon={<ExpandMore />} id="multitaper-title" aria-controls="multitaper-content">
      <Typography variant="subtitle1">Multitaper spectrum{running ? ' · Running' : ''}</Typography>
    </AccordionSummary>
    <AccordionDetails><Stack spacing={2}>
      <Typography variant="body2">
        Use the selected normalization and one continuous Poisson light curve with 16–65,536 fully exposed bins.
        Increasing the time-bandwidth product reduces fluctuations and broadens narrow peaks.
      </Typography>
      <TextField select label="Time-bandwidth product (NW)" size="small" value={nw}
        onChange={event => setNw(Number(event.target.value))}
        helperText="Keep tapers with more than 90% spectral concentration.">
        {[3, 4, 5, 6].map(value => <MenuItem key={value} value={value}>{value}</MenuItem>)}
      </TextField>
      <FormControlLabel label="Use adaptive weights" control={
        <Switch checked={adaptive} onChange={event => setAdaptive(event.target.checked)} />
      } />
      <TextField label="Multitaper rebin factor" type="number" size="small"
        value={factorText} onChange={event => setFactorText(event.target.value)}
        slotProps={{ htmlInput: { min: 1, step: 1, max: 32767 } }} error={!validFactor}
        helperText={validFactor
          ? 'Use 1 for the original spectrum. Larger factors average complete groups of adjacent frequencies.'
          : 'Enter an integer from 1 to 32,767 that fits the frequency grid.'} />
      <TextField label="Store multitaper spectrum as (optional)" size="small" value={output}
        onChange={event => setOutput(event.target.value)} error={Boolean(problem)}
        helperText={problem ?? 'Save powers, Stingray errors and log-power variance for General I/O export.'} />
      <Button variant="outlined" onClick={compute} disabled={!ready}>Compute multitaper spectrum</Button>
      {running && <>
        <LinearProgress aria-label="Multitaper progress" />
        <Typography role="status">{job?.progress_message || 'Preparing light curve'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel multitaper</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="multitaper" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
      {result && <TaperPlots data={result} id={resultIdentity?.resultId ?? 'plot'} />}
    </Stack></AccordionDetails>
  </Accordion>;
}
