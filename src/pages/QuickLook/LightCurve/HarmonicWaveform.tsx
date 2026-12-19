import { useState } from 'react';
import { Accordion, AccordionDetails, AccordionSummary, Alert, Button, LinearProgress,
  Stack, TextField, Typography } from '@mui/material';
import ExpandMore from '@mui/icons-material/ExpandMore';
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

import { parsePositiveNumber } from '@/utils/numbers';

interface Waveform {
  lightcurve_name: string;
  lightcurve_id: string;
  phase: number[];
  rate: number[];
  rate_err: number[];
  frequency_hz: number;
  first_fractional_rms: number;
  second_fractional_rms: number;
  first_phase_rad: number;
  second_phase_rad: number;
  phase_difference_rad: number;
  mean_rate: number;
  warnings: string[];
}

interface Props {
  name: string;
  id: string;
  dt: number;
  bins: number;
  disabled: boolean;
}

const prefix = 'QuickLook/LightCurve/harmonicWaveform:';

export default function HarmonicWaveform({ name, id, dt, bins, disabled }: Props) {
  const [bin, setBin] = useWorkspaceState(prefix + 'bin', '1');
  const [samples, setSamples] = useWorkspaceState(prefix + 'samples', '64');
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [cancelError, setCancelError] = useState('');
  const { job, result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    warnings, runWithProgress, backendAvailable } = useAnalysisRunner<Waveform>('Harmonic waveform');
  const problem = storeAsError(output);
  const k = parsePositiveNumber(bin);
  const count = parsePositiveNumber(samples);
  const usable = bins >= 5 && bins <= 100000 && dt > 0 && Number.isFinite(bins * dt);
  const maxBin = Math.floor((bins - 1) / 4);
  const frequency = k !== null && Number.isInteger(k) && k <= maxBin && usable ? k / (bins * dt) : null;
  const validCount = count !== null && Number.isInteger(count) && count >= 8 && count <= 512;
  const settings = { name, expected_result_id: id, fundamental_bin: k, phase_samples: count,
    ...storeAsParam(output) };
  const enabled = !disabled && backendAvailable && !running && !problem && validCount && frequency !== null;

  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<Waveform>(
      () => apiClient.post<{ job_id: string }>('/api/lightcurve/harmonic-waveform',
        { ...settings, background: true }), { onJob }
    ), settings);
  }

  async function cancel() {
    if (!job) return;
    const generation = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(generation)) setCancelError(response.message);
  }

  return <Accordion disableGutters variant="outlined" defaultExpanded={running || !!result} sx={{ mt: 2 }}>
    <AccordionSummary expandIcon={<ExpandMore />} id="waveform-heading" aria-controls="waveform-panel">
      <Typography variant="subtitle1">Harmonic waveform{running ? ' · Running' : ''}</Typography>
    </AccordionSummary>
    <AccordionDetails><Stack spacing={2}>
      <Typography variant="body2">
        Reconstruct one cycle from the mean and two Fourier harmonics of {name}.
        Use one continuous interval of 5 to 100,000 fully exposed bins with integer Poisson counts.
        Phase starts at the first bin centre and increases with time.
      </Typography>
      {!usable && <Alert severity="warning">Choose a curve with 5 to 100,000 regularly spaced bins.</Alert>}
      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
        <TextField fullWidth size="small" label="Fundamental Fourier bin" value={bin}
          onChange={event => setBin(event.target.value)} error={usable && frequency === null}
          helperText={!usable ? undefined : frequency === null
            ? `Choose an integer from 1 to ${maxBin} to keep both harmonics below Nyquist.`
            : `Frequencies ${frequency.toPrecision(6)} and ${(2 * frequency).toPrecision(6)} Hz`} />
        <TextField fullWidth size="small" label="Phase samples" value={samples}
          onChange={event => setSamples(event.target.value)} error={!validCount}
          helperText="Choose 8 to 512 points over one cycle." />
      </Stack>
      <TextField size="small" label="Store waveform as (optional)" value={output}
        onChange={event => setOutput(event.target.value)} error={Boolean(problem)}
        helperText={problem ?? 'Save the phase, count rate and pointwise Poisson errors for export.'} />
      <Button variant="outlined" disabled={!enabled} onClick={compute}>Compute harmonic waveform</Button>
      {running && <>
        <LinearProgress aria-label="Harmonic waveform progress" />
        <Typography role="status">{job?.progress_message || 'Preparing observed counts'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel harmonic waveform</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="harmonic_waveform" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result && result.lightcurve_id !== id &&
        <Alert severity="warning">Showing the waveform from {result.lightcurve_name}.</Alert>}
      <UtilityWarnings warnings={warnings} result={result} />
      {result && <>
        <Typography variant="body2">
          Fundamental {result.frequency_hz.toPrecision(7)} Hz · Mean {result.mean_rate.toPrecision(6)} counts/s
          <br />Fractional rms {result.first_fractional_rms.toPrecision(5)} and {result.second_fractional_rms.toPrecision(5)}
          <br />Fourier phases {result.first_phase_rad.toPrecision(6)} and {result.second_phase_rad.toPrecision(6)} rad
          <br />Phase difference (φ₂/2 − φ₁) mod π = {result.phase_difference_rad.toPrecision(6)} rad
        </Typography>
        <PlotlyChart workspaceKey={prefix + (resultIdentity?.resultId ?? 'plot')} height={340}
          data={[{ type: 'scatter', mode: 'lines+markers', name: 'Reconstructed rate',
            x: result.phase.slice(), y: result.rate.slice(),
            error_y: { type: 'data', array: result.rate_err.slice(), visible: true } }]}
          layout={{ xaxis: { title: { text: 'Phase (rad)' } },
            yaxis: { title: { text: 'Count rate (counts/s)' } } }} />
      </>}
    </Stack></AccordionDetails>
  </Accordion>;
}
