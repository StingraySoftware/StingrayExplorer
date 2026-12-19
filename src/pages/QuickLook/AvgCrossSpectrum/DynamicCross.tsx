import { useState } from 'react';
import { Alert, Button, Card, CardContent, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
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

const prefix = 'QuickLook/AvgCrossSpectrum/dynamic:';
const components = {
  power_real: 'Real cross power', power_imag: 'Imaginary cross power', magnitude: 'Magnitude', phase: 'Phase (rad)',
};
type Component = keyof typeof components;
interface CrossMap {
  time: number[];
  freq: number[];
  power_real: number[];
  power_imag: number[];
  phase: (number | null)[];
  norm: string;
  metadata?: { units?: Record<string, string> };
  n_segments: number;
  n_freq: number;
  dt: number;
  segment_size: number;
  warnings: string[];
}

// Explicit cell edges keep the original widths on either side of a gap.
// Each missing interval takes just one null column regardless of its duration.
export function crossMapGrid(data: CrossMap, component: Component) {
  const x: number[] = [];
  const y = data.freq.slice(0, data.n_freq);
  const z = y.map(() => [] as (number | null)[]);
  const half = data.segment_size / 2;
  for (let i = 0; i < data.n_segments; i++) {
    const start = i * data.n_freq;
    const time = data.time[start];
    if (i === 0) x.push(time - half);
    else if (time - x[x.length - 1] > half + data.dt / 2) {
      x.push(time - half);
      z.forEach(row => row.push(null));
    }
    x.push(time + half);
    z.forEach((row, bin) => {
      const j = start + bin;
      row.push(component === 'magnitude' ? Math.hypot(data.power_real[j], data.power_imag[j]) : data[component][j]);
    });
  }
  return { x, y, z };
}

function DynamicPlot({ result, id }: { result: CrossMap; id: string }) {
  const [component, setComponent] = useWorkspaceState<Component>(prefix + 'component', 'power_real');
  const current = Object.hasOwn(components, component) ? component : 'power_real';
  const powerUnit = result.metadata?.units?.[current === 'power_imag' ? 'power_imag' : 'power_real'];
  const powerLabel = [result.norm, powerUnit].filter(Boolean).join(', ');
  const trace: Data = {
    type: 'heatmap', ...crossMapGrid(result, current), hoverongaps: false, connectgaps: false,
    colorscale: current === 'magnitude' ? 'Viridis' : 'RdBu',
    ...(current === 'phase' ? { zmin: -Math.PI, zmax: Math.PI } : current === 'magnitude' ? {} : { zmid: 0 }),
    colorbar: { title: { text: current === 'phase' ? 'rad' : powerLabel } },
  };
  return <>
    <Typography variant="body2">
      {result.n_segments} segments · {result.segment_size} s each · {result.n_freq} frequencies · {result.norm}
    </Typography>
    <TextField select size="small" label="Cross component" value={current}
      onChange={event => setComponent(event.target.value as Component)}>
      {Object.entries(components).map(([field, label]) => <MenuItem key={field} value={field}>{label}</MenuItem>)}
    </TextField>
    <PlotlyChart workspaceKey={prefix + id + ':' + current} data={[trace]} layout={{
      xaxis: { title: { text: 'Time (s)' } }, yaxis: { title: { text: 'Frequency (Hz)' } },
    }} />
  </>;
}

interface Props {
  pair: { lightcurve_names: string[]; expected_lightcurve_ids: string[] };
  duration: number | null;
  norm: string;
  enabled: boolean;
}

export default function DynamicCross({ pair, duration, norm, enabled }: Props) {
  const runner = useAnalysisRunner<CrossMap>('Dynamical cross spectrum');
  const { job, result, resultIdentity, resultStatus, resultInputs, error, running, backendAvailable } = runner;
  const [output, setOutput] = useWorkspaceState(prefix + 'name', '');
  const [cancelError, setCancelError] = useState('');
  const problem = storeAsError(output);
  const settings = { operation: 'dynamical_cross_spectrum', ...pair, segment_size: duration, norm, ...storeAsParam(output) };
  const ready = enabled && backendAvailable && !running && !problem && duration !== null;
  function compute() {
    if (!ready) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<CrossMap>(
      () => apiClient.post<{ job_id: string }>('/api/spectrum/lightcurve-pair', { ...settings, background: true }),
      { onJob }
    ), settings);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }
  return <Card variant="outlined" component="section" aria-label="Dynamical cross spectrum" sx={{ mb: 2 }}>
    <CardContent><Stack spacing={2}>
      <Typography variant="h6">Dynamical cross spectrum</Typography>
      <Typography variant="body2">
        Use the selected light curves, segment size and normalization to see changes over time.
        Gaps stay blank. Up to 65,536 time-frequency cells.
      </Typography>
      <TextField label="Store cross map as (optional)" size="small" value={output}
        onChange={event => setOutput(event.target.value)} error={Boolean(problem)}
        helperText={problem ?? 'Save the full complex table for General I/O export.'} />
      <Button variant="outlined" onClick={compute} disabled={!ready}>Compute cross map</Button>
      {running && <>
        <LinearProgress aria-label="Cross map progress" />
        <Typography role="status">{job?.progress_message || 'Preparing light curves'}</Typography>
        {job && <Button onClick={() => void cancel()}>Cancel cross map</Button>}
        {cancelError && <Alert severity="warning">{cancelError}</Alert>}
      </>}
      {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
      <StoredResultNotice kind="dynamical_cross_spectrum" name={resultInputs?.output_name}
        resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
      <AnalysisResultIdentity inputs={resultInputs} currentInputs={settings} identity={resultIdentity}
        status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
      {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
      {result && <DynamicPlot result={result} id={resultIdentity?.resultId ?? 'plot'} />}
    </Stack></CardContent>
  </Card>;
}
