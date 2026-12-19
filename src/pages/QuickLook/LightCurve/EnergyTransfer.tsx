import { useState } from 'react';
import { Accordion, AccordionDetails, AccordionSummary, Alert, Button, LinearProgress,
  MenuItem, Stack, TextField, Typography } from '@mui/material';
import ExpandMore from '@mui/icons-material/ExpandMore';
import type { Data } from 'plotly.js';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { useWorkspaceState } from '@/api/workspaceSession';
import { jobApi } from '@/api/jobApi';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';

interface Transfer {
  lightcurve_name: string;
  lightcurve_id: string;
  n_channels: number;
  n: number;
  first_bin_center: string;
  energy_lo: number[];
  energy_hi: number[];
  lag: number[];
  time_offset: number[];
  weight: number[];
  gain: number[];
  time_response: number[];
  energy_response: number[];
  prediction: (number | null)[];
  prediction_err: (number | null)[];
  warnings: string[];
}

interface Props {
  name: string;
  id: string;
  bins: number;
  dt: number;
  disabled: boolean;
}

const prefix = 'QuickLook/LightCurve/energyTransfer:';

function TransferPlot({ result, plotKey }: { result: Transfer; plotKey: string }) {
  const [view, setView] = useWorkspaceState(prefix + 'view', 'predictions');
  const starts = Array.from({ length: result.n_channels }, (_, i) => i * result.n);
  const energies = starts.map(i => (result.energy_lo[i] + result.energy_hi[i]) / 2);
  const labels = starts.map(i => `${result.energy_lo[i]}–${result.energy_hi[i]} keV`);
  let data: Data[];
  let xTitle = 'Response delay (s)';
  let yTitle = 'Mean weight';
  if (view === 'matrix') {
    yTitle = 'Energy (keV)';
    data = [{ type: 'heatmap', x: result.lag.slice(0, result.n), y: energies,
      z: starts.map(i => result.weight.slice(i, i + result.n)), colorscale: 'Viridis',
      colorbar: { title: { text: 'Weight' } } }];
  } else if (view === 'time') {
    data = [{ type: 'scatter', mode: 'lines', x: result.lag.slice(0, result.n),
      y: result.time_response.slice(0, result.n), name: 'Channel average' }];
  } else if (view === 'energy') {
    xTitle = 'Energy (keV)';
    data = [{ type: 'bar', x: energies, y: starts.map(i => result.energy_response[i]),
      text: labels, name: 'Lag average' }];
  } else {
    xTitle = 'Time from first driver centre (s)';
    yTitle = 'Predicted counts per bin';
    data = starts.map((i, j) => {
      const first = result.prediction.slice(i, i + result.n).findIndex(value => value !== null);
      const start = i + first;
      const end = i + result.n;
      return { type: 'scatter', mode: first === result.n - 1 ? 'markers' : 'lines',
        name: labels[j], x: result.time_offset.slice(start, end),
        y: result.prediction.slice(start, end) as number[],
        error_y: { type: 'data', array: result.prediction_err.slice(start, end) as number[], visible: true } };
    });
  }
  return <>
    <TextField select size="small" label="Transfer view" value={view} onChange={e => setView(e.target.value)}>
      <MenuItem value="predictions">Predicted counts</MenuItem>
      <MenuItem value="matrix">Energy and delay matrix</MenuItem>
      <MenuItem value="time">Mean across channels</MenuItem>
      <MenuItem value="energy">Mean across all lags</MenuItem>
    </TextField>
    <Typography variant="body2">
      Driver origin {result.first_bin_center} s · {result.n} bins
      {starts.map((i, j) => <span key={i}><br />{labels[j]} · gain {result.gain[i].toPrecision(6)}</span>)}
    </Typography>
    <PlotlyChart workspaceKey={plotKey + ':' + view} height={390} data={data}
      layout={{ xaxis: { title: { text: xTitle } }, yaxis: { title: { text: yTitle } } }} />
  </>;
}

export default function EnergyTransfer({ name, id, bins, dt, disabled }: Props) {
  const [start, setStart] = useWorkspaceState(prefix + 'start', '2');
  const [step, setStep] = useWorkspaceState(prefix + 'step', '2');
  const [rows, setRows] = useWorkspaceState(prefix + 'rows', '0, 1, 1\n80, 40, 0.1');
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [cancelError, setCancelError] = useState('');
  const { job, result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    warnings, runWithProgress, backendAvailable } = useAnalysisRunner<Transfer>('Energy transfer');
  const problem = storeAsError(output);
  const low = parseNumber(start);
  const width = parsePositiveNumber(step);
  const channels = rows.trim().split(/\r?\n/).map(line => {
    const values = line.split(',').map(parseNumber);
    if (values.length !== 3) return null;
    const [delay, span, gain] = values;
    if (delay === null || span === null || gain === null || !Number.isInteger(delay) ||
        !Number.isInteger(span) || delay < 0 || span < 1 || gain <= 0 || delay + span > bins) return null;
    return { delay_bins: delay, width_bins: span, intensity: gain };
  });
  const bad = channels.indexOf(null);
  const valid = bad < 0 && channels.length >= 2 && channels.length <= 16 &&
    channels.length <= bins && bins * channels.length <= 65536;
  const settings = { name, expected_result_id: id, energy_start: low, energy_step: width,
    channels, ...storeAsParam(output) };
  const enabled = !disabled && backendAvailable && !running && !problem && valid &&
    low !== null && low >= 0 && width !== null;

  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<Transfer>(
      () => apiClient.post<{ job_id: string }>('/api/lightcurve/energy-transfer',
        { ...settings, background: true }), { onJob }
    ), settings);
  }

  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }

  return <Accordion disableGutters variant="outlined" defaultExpanded={running || !!result} sx={{ mt: 2 }}>
    <AccordionSummary expandIcon={<ExpandMore />} id="transfer-heading" aria-controls="transfer-panel">
      <Typography variant="subtitle1">Energy transfer{running ? ' · Running' : ''}</Typography>
    </AccordionSummary>
    <AccordionDetails><Stack spacing={2}>
      <Typography variant="body2">
        Predict energy channels from {name} with a rectangular response per channel.
        Use one continuous run of fully exposed Poisson bins. Energies label model outputs
        and do not filter the observed photons.
      </Typography>
      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
        <TextField label="First energy edge (keV)" size="small" fullWidth value={start}
          onChange={e => setStart(e.target.value)} error={low === null || low < 0} />
        <TextField label="Channel width (keV)" size="small" fullWidth value={step}
          onChange={e => setStep(e.target.value)} error={width === null} />
      </Stack>
      <TextField label="Channel responses" multiline minRows={2} maxRows={16} value={rows}
        onChange={e => setRows(e.target.value)} error={!valid}
        helperText={bad >= 0 ? `Check row ${bad + 1}. Use whole bins, a positive weight and delay plus width up to ${bins}.`
          : !valid ? 'Use 2–16 channels, at most one per driver bin and 65,536 cells total.'
          : 'One row per channel in order of increasing energy. Enter delay in bins, width in bins, weight per bin.'} />
      {valid && low !== null && low >= 0 && width !== null && <Typography variant="body2">
        {channels.map((c, i) => c && <span key={i}>
          {low + width * i}–{low + width * (i + 1)} keV · delay {c.delay_bins * dt} s
          {' '}· width {c.width_bins * dt} s · gain {c.width_bins * c.intensity}<br />
        </span>)}
      </Typography>}
      <TextField label="Store transfer as (optional)" size="small" value={output}
        onChange={e => setOutput(e.target.value)} error={!!problem}
        helperText={problem ?? 'Name the matrix and predictions to export the full table.'} />
      <Button variant="outlined" disabled={!enabled} onClick={compute}>Predict energy channels</Button>
      {running && <>
        <LinearProgress aria-label="Energy transfer progress" />
        <Typography role="status">{job?.progress_message || 'Preparing observed counts'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel energy transfer</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="energy_transfer" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result && result.lightcurve_id !== id &&
        <Alert severity="warning">Showing the predictions from {result.lightcurve_name}.</Alert>}
      <UtilityWarnings warnings={warnings} result={result} />
      {result && <TransferPlot result={result} plotKey={prefix + (resultIdentity?.resultId ?? 'plot')} />}
    </Stack></AccordionDetails>
  </Accordion>;
}
