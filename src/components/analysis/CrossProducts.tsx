import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Checkbox, Divider, FormControlLabel, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useWorkspaceState } from '@/api/workspaceSession';
import { apiClient } from '@/api/client';
import type { PowerSpectrumData } from '@/api/spectrumApi';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { jobApi } from '@/api/jobApi';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { parsePositiveNumber } from '@/utils/numbers';
import CrossDelay from './CrossDelay';
import ComplexCovariance from './ComplexCovariance';
import AnalysisResultIdentity from './AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from './StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';

interface Source {
  page: 'CrossSpectrum' | 'AvgCrossSpectrum';
  name: string;
  id: string;
  disabled: boolean;
}

interface Probabilities {
  freq: number[];
  cospectrum: number[];
  log10_p_local: number[];
  log10_p_bonferroni: number[];
  significant: boolean[];
  n_trials: number;
  n_segments: number;
  warnings: string[];
  alpha: number;
  parent_result_id: string;
}

export function peakSummary(result: Probabilities) {
  const strongest = result.log10_p_local.reduce((best, value, i, values) => value < values[best] ? i : best, 0);
  return {
    count: result.significant.filter(Boolean).length,
    frequency: result.freq[strongest],
    local: result.log10_p_local[strongest],
    adjusted: result.log10_p_bonferroni[strongest],
  };
}

function PeakPlot({ result, plotKey }: { result: Probabilities; plotKey: string }) {
  const peak = peakSummary(result);
  return <>
    <Typography variant="subtitle2">
      {peak.count} of {result.n_trials} bins pass the Bonferroni threshold at α = {result.alpha}.
      {' '}Strongest bin at {peak.frequency.toPrecision(6)} Hz.
    </Typography>
    <Typography variant="body2">
      Local log₁₀ p = {peak.local.toPrecision(5)} · corrected log₁₀ p = {peak.adjusted.toPrecision(5)}
    </Typography>
    <PlotlyChart workspaceKey={plotKey} data={[{
      x: result.freq.slice(), y: result.cospectrum.slice(), type: 'scattergl', mode: 'markers',
      marker: { color: result.significant.map(pass => pass ? '#e57d20' : '#009f99'),
        symbol: result.significant.map(pass => pass ? 'diamond' : 'circle') },
      text: result.log10_p_bonferroni.map(p => 'Corrected log₁₀ p = ' + p.toPrecision(5)),
    }]} layout={{
      xaxis: { title: { text: 'Frequency (Hz)' } },
      yaxis: { title: { text: 'Real cross power (Leahy)' } },
    }} height={300} />
  </>;
}

function Significance({ page, name, id, disabled }: Source) {
  const key = 'QuickLook/' + page + '/cospectrum:';
  const [alpha, setAlpha] = useWorkspaceState(key + 'alpha', '0.01');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [confirmed, setConfirmed] = useState('');
  const [cancelError, setCancelError] = useState('');
  const runner = useAnalysisRunner<Probabilities>(page + ' cospectral significance');
  const { result, job, running, backendAvailable } = runner;
  const level = parsePositiveNumber(alpha);
  const invalid = level === null || level >= 1;
  const problem = storeAsError(output);
  const settings = { name, expected_result_id: id, alpha: level, independent_noise: true, ...storeAsParam(output) };
  const inputs = { operation: 'cospectral_significance', ...settings };
  const ready = !disabled && backendAvailable && !running && !invalid && !problem && confirmed === id;
  function compute() {
    if (!ready) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Probabilities>(
      () => apiClient.post<{ job_id: string }>('/api/spectrum/cospectral-significance', { ...settings, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  return <Stack component="section" aria-label="Cospectral significance" spacing={2}>
    <Typography variant="h6">Cospectral significance</Typography>
    <Typography variant="body2">Test for positive peaks in the real Leahy cross power at the original frequencies.
      The Bonferroni correction covers this spectrum only. Shared photons, red noise and dead time invalidate the model.</Typography>
    <FormControlLabel label="Both channels have independent white Poisson noise"
      control={<Checkbox checked={confirmed === id} onChange={event => setConfirmed(event.target.checked ? id : '')} />} />
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
      <TextField size="small" label="Family-wise probability" value={alpha} error={invalid}
        onChange={event => setAlpha(event.target.value)} helperText="Between 0 and 1, exclusive" />
      <TextField size="small" label="Store probabilities as (optional)" value={output} error={Boolean(problem)}
        onChange={event => setOutput(event.target.value)} helperText={problem ?? 'Save every tested bin for export'} />
    </Stack>
    <Button disabled={!ready} variant="outlined" onClick={compute}>Test cospectral peaks</Button>
    {running && <>
      <LinearProgress aria-label="Cospectral significance progress" />
      <Typography role="status">{job?.progress_message || 'Preparing spectrum'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel significance test</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {runner.error && <Alert severity={runner.error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{runner.error}</Alert>}
    {result && result.parent_result_id !== id &&
      <Alert severity="warning">These probabilities belong to an earlier spectrum with ID {result.parent_result_id}.</Alert>}
    <StoredResultNotice kind="cospectral_significance" name={runner.resultInputs?.output_name}
      resultId={runner.resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
    <AnalysisResultIdentity inputs={runner.resultInputs} currentInputs={inputs} identity={runner.resultIdentity}
      status={runner.resultStatus} latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE} />
    {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
    {result && <PeakPlot result={result} plotKey={key + runner.resultIdentity?.resultId} />}
  </Stack>;
}

interface Props extends Source {
  norm?: string;
  catalog?: Array<{ name: string; result_id?: string | null }>;
}

export default function CrossProducts({ norm, catalog, ...source }: Props) {
  const { name, id, page, disabled } = source;
  const key = 'QuickLook/' + page + '/conversion:';
  const [target, setTarget] = useWorkspaceState(key + 'norm', 'frac');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const client = useQueryClient();
  const runner = useAnalysisRunner<PowerSpectrumData>(page + ' normalization');
  const { result, resultIdentity, resultStatus, resultInputs, running, error } = runner;
  const problem = storeAsError(output);
  const params = { name, expected_result_id: id, norm: target, ...storeAsParam(output) };
  const inputs = { operation: 'renormalize_cross_spectrum', ...params };
  const ready = !disabled && runner.backendAvailable && !running && target !== norm && !problem && output !== name;
  const magnitudeLabels = [result?.norm, result?.metadata?.units?.power].filter(Boolean);
  const stored = catalog?.some(row => row.name === result?.name && row.result_id === result?.result_id);
  async function convert() {
    if (!ready) return;
    await runner.run(() => apiClient.post<PowerSpectrumData>('/api/spectrum/renormalize-cross', params), inputs);
    await client.invalidateQueries({ queryKey: ['spectra'] });
  }
  return <Stack spacing={2}>
    <Divider />
    <Stack spacing={2} component="section" aria-label="Cross normalization">
      <Typography variant="h6">Cross normalization</Typography>
      <Typography variant="body2">Convert both complex components and errors of {name} ({norm}). The source is preserved.</Typography>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <TextField size="small" label="Target normalization" select value={target} sx={{ minWidth: 200 }}
          onChange={event => setTarget(event.target.value)}>
          {['leahy', 'frac', 'abs', 'none'].map(value => <MenuItem key={value} value={value} disabled={value === norm}>{value}</MenuItem>)}
        </TextField>
        <TextField size="small" label="Store conversion as (optional)" value={output}
          error={Boolean(problem) || output === name} helperText={output === name ? 'Use a new name' : problem}
          onChange={event => setOutput(event.target.value)} />
        <Button disabled={!ready} variant="outlined" onClick={() => void convert()}>Convert cross spectrum</Button>
      </Stack>
      {error && <Alert severity="error">{error}</Alert>}
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
        result={result} status={resultStatus} exportType={stored && runner.backendAvailable && !runner.resultStale ? 'spectrum' : undefined} />
      {result && resultInputs?.expected_result_id !== id && <Alert severity="warning">Conversion of an earlier spectrum.</Alert>}
      {result?.name && catalog && !stored && <Alert severity="warning">The converted spectrum is unavailable. This plot is read-only.</Alert>}
      {result?.warnings?.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
      {result && <PlotlyChart workspaceKey={key + resultIdentity?.resultId} data={[{
        x: result.freq.slice(), y: result.power.slice(), type: 'scattergl', mode: 'lines',
      }]} layout={{
        xaxis: { title: { text: 'Frequency (Hz)' } },
        yaxis: { title: { text: magnitudeLabels.length ? `Cross magnitude (${magnitudeLabels.join(', ')})` : 'Cross magnitude' } },
      }} height={280} />}
    </Stack>
    <Divider />
    <Significance {...source} />
    <Divider />
    <ComplexCovariance {...source} />
    <Divider />
    <CrossDelay {...source} />
  </Stack>;
}
