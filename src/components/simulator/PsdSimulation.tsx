import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, CardContent, Grid, LinearProgress, MenuItem, Stack,
  TextField, Typography } from '@mui/material';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { apiClient } from '@/api/client';
import { jobApi } from '@/api/jobApi';
import { modelingApi } from '@/api/modelingApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';

interface Fit {
  name: string;
  result_id: string;
  model: string;
  parent: { name: string; result_id: string };
}

interface Draw {
  spectrum_name: string;
  spectrum_id: string;
  n: number;
  dt: number;
  mean: number;
  rms: number;
  seed: number;
  mode: string;
  time: number[];
  counts: number[];
  frequency: (number | null)[];
  shape: (number | null)[];
  warnings: string[];
}

const prefix = 'Simulator:psd:';
const methods = [
  ['measured', 'Measured powers'],
  ['power_law', 'Power law'],
  ['fit', 'Stored PSD fit'],
];

export default function PsdSimulation() {
  const [selected, setSelected] = useWorkspaceState(prefix + 'spectrum', '');
  const [mode, setMode] = useWorkspaceState(prefix + 'mode', 'measured');
  const [fitId, setFitId] = useWorkspaceState(prefix + 'fit', '');
  const [beta, setBeta] = useWorkspaceState(prefix + 'index', '1');
  const [fraction, setFraction] = useWorkspaceState(prefix + 'rms', '0.4');
  const [seedText, setSeed] = useWorkspaceState(prefix + 'seed', '1909');
  const [output, setOutput] = useWorkspaceState(prefix + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const { job, result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    warnings, runWithProgress, backendAvailable } = useAnalysisRunner<Draw>('Timmer–Koenig simulation');
  const epoch = captureBackendEpoch();
  const catalog = useQuery({
    queryKey: ['modeling-spectra', epoch.version], queryFn: modelingApi.listSpectra,
    enabled: backendAvailable, retry: false, refetchOnWindowFocus: false,
  });
  const fits = useQuery({
    queryKey: ['psd-simulation-fits', epoch.version],
    queryFn: () => apiClient.get<Fit[]>('/api/modeling/fits'),
    enabled: backendAvailable && mode === 'fit', retry: false,
  });
  const sources = catalog.data?.success ? (catalog.data.data ?? []).filter(s => s.eligible && s.result_id) : [];
  const source = sources.find(s => s.result_id === selected);
  const choices = fits.data?.success ? (fits.data.data ?? []).filter(f =>
    f.parent.result_id === source?.result_id && f.parent.name === source?.name) : [];
  const fit = choices.find(f => f.result_id === fitId);
  const seed = parseNumber(seedText);
  const index = parseNumber(beta);
  const rms = parsePositiveNumber(fraction);
  const validRms = rms !== null && rms <= 1;
  const validSeed = seed !== null && Number.isInteger(seed) && seed >= 0 && seed <= 4294967295;
  const validIndex = index !== null && Math.abs(index) <= 6;
  const enabled = backendAvailable && !running && !!source && validRms && validSeed && !storeAsError(output) &&
    (mode === 'measured' || (mode === 'fit' && !!fit) || (mode === 'power_law' && validIndex));
  const settings = {
    name: source?.name, expected_result_id: source?.result_id, mode, seed, rms,
    ...(mode === 'fit' && { fit_name: fit?.name, expected_fit_id: fit?.result_id }),
    ...(mode === 'power_law' && { index }), ...storeAsParam(output),
  };
  function simulate() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<Draw>(
      () => apiClient.post<{ job_id: string }>('/api/simulator/psd', settings), { onJob }
    ), settings);
  }
  async function cancel() {
    if (!job) return;
    const before = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(before)) setCancelError(response.message);
  }
  const plot = prefix + (resultIdentity?.resultId ?? 'plot');
  return <Grid container spacing={3}>
    <Grid size={{ xs: 12, lg: 4 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
      <Typography variant="h6">Timmer–Koenig simulation</Typography>
      <Typography variant="body2">
        Draw a Gaussian series using the measured mean and sampling of one segment.
        Choose an original Poisson PSD with an even segment length of 8 to 32,768 bins.
        The model uses a relative clock, with no gaps or added photon noise.
      </Typography>
      <TextField select label="Source power spectrum" value={source?.result_id ?? ''}
        onChange={e => { setSelected(e.target.value); setFitId(''); }} size="small">
        <MenuItem value="">Select a spectrum</MenuItem>
        {sources.map(s => <MenuItem key={s.result_id} value={s.result_id ?? ''}>
          {s.name} · {s.n_bins} frequencies · {s.norm}
        </MenuItem>)}
      </TextField>
      {catalog.error || catalog.data?.success === false
        ? <Alert severity="error">Could not load stored spectra.</Alert>
        : !catalog.isPending && !source && <Alert severity="info">{selected
          ? 'Select the current spectrum again. The saved source is unavailable.'
          : 'Store a single or averaged power spectrum in QuickLook first.'}</Alert>}
      <TextField select label="PSD shape" size="small" value={mode} onChange={e => setMode(e.target.value)}>
        {methods.map(([key, label]) => <MenuItem key={key} value={key}>{label}</MenuItem>)}
      </TextField>
      {mode === 'fit' && <>
        <TextField select label="Fitted model" size="small" value={fit?.result_id ?? ''}
          onChange={e => setFitId(e.target.value)} helperText="Power outside the fitted interval is set to zero.">
          <MenuItem value="">Select a fit</MenuItem>
          {choices.map(f => <MenuItem key={f.result_id} value={f.result_id}>{f.name} · {f.model}</MenuItem>)}
        </TextField>
        {fits.error || fits.data?.success === false ? <Alert severity="error">Could not load fits.</Alert>
          : source && !fits.isPending && !choices.length && <Alert severity="info">
            Fit this exact spectrum in Model Builder or MLE Fitting first.
          </Alert>}
      </>}
      <Button size="small" disabled={!backendAvailable || running} onClick={() => {
        void catalog.refetch();
        if (mode === 'fit') void fits.refetch();
      }}>Refresh inputs</Button>
      {mode === 'power_law' && <TextField size="small" label="Power-law index" value={beta}
        onChange={e => setBeta(e.target.value)} error={!validIndex} helperText="Power ∝ f⁻ᵝ. Enter β from −6 to 6." />}
      <TextField size="small" label="Fractional rms" value={fraction} error={!validRms}
        onChange={e => setFraction(e.target.value)} helperText="Greater than zero and at most one. Sets the amplitude." />
      <TextField size="small" label="Random seed" value={seedText} error={!validSeed}
        onChange={e => setSeed(e.target.value)} helperText="Integer from 0 to 4,294,967,295." />
      <StoreAsField value={output} onChange={setOutput} />
      <Button variant="contained" disabled={!enabled} onClick={simulate}>Simulate from PSD</Button>
      {running && <>
        <LinearProgress aria-label="Simulation progress" />
        <Typography role="status">{job?.progress_message || 'Preparing spectrum'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel simulation</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
    </Stack></CardContent></Card></Grid>
    <Grid size={{ xs: 12, lg: 8 }}><Card variant="outlined"><CardContent><Stack spacing={2}>
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="psd_simulation" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      <UtilityWarnings warnings={warnings} result={result} />
      {result ? <>
        <Typography variant="h6">Simulated series from {result.spectrum_name}</Typography>
        <Typography variant="body2">
          {result.n} bins × {result.dt} s · mean {result.mean.toPrecision(6)} counts per bin ·
          fractional rms {result.rms} · seed {result.seed}
        </Typography>
        <PlotlyChart workspaceKey={plot + ':time'} height={320}
          data={[{ type: 'scattergl', mode: 'lines', x: result.time, y: result.counts, name: 'Simulated' }]}
          layout={{ xaxis: { title: { text: 'Relative time (s)' } }, yaxis: { title: { text: 'Simulated counts per bin' } } }} />
        <Typography variant="subtitle1">Input PSD shape · {methods.find(([m]) => m === result.mode)?.[1]}</Typography>
        <PlotlyChart workspaceKey={plot + ':shape'} height={260}
          data={[{ type: 'scattergl', mode: 'lines', x: result.frequency.slice(0, result.n / 2),
            y: result.shape.slice(0, result.n / 2), name: 'Input shape' }]}
          layout={{ xaxis: { title: { text: 'Frequency (Hz)' } }, yaxis: { title: { text: 'Relative power (peak = 1)' } } }} />
      </> : <Typography>Select a power spectrum to simulate a time series and inspect its input PSD.</Typography>}
    </Stack></CardContent></Card></Grid>
  </Grid>;
}
