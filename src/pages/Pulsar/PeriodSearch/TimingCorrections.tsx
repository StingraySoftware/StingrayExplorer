import { useEffect, useState } from 'react';
import { Alert, Button, Collapse, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { apiClient } from '@/api/client';
import type { EventListSummary } from '@/api/dataApi';
import { jobApi } from '@/api/jobApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import { nameError } from '@/utils/derivedName';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';

const key = 'Pulsar/Corrections:';
type Props = {
  source?: EventListSummary;
  sources: EventListSummary[];
  select: (row: EventListSummary) => void;
};
interface Correction {
  name: string;
  dataset_id: string;
  n_events: number;
  timesys: string;
  timeref: string;
  minimum_delta_s: number;
  maximum_delta_s: number;
  warnings: string[];
}

export function skyPosition(ra: string, dec: string) {
  const ra_deg = parseNumber(ra);
  const dec_deg = parseNumber(dec);
  if (ra_deg === null || ra_deg < 0 || ra_deg >= 360 || dec_deg === null || Math.abs(dec_deg) > 90) return null;
  return { ra_deg, dec_deg };
}

export function binaryOrbit(axis: string, period: string, epoch: string, eccentricity: string, omega: string) {
  const axis_light_s = parsePositiveNumber(axis);
  const period_s = parsePositiveNumber(period);
  const e = parseNumber(eccentricity);
  const omega_deg = parseNumber(omega);
  if (!axis_light_s || !period_s || e === null || e < 0 || e >= 1 ||
    2 * Math.PI * axis_light_s / period_s >= 1 - e || omega_deg === null || omega_deg < 0 ||
    omega_deg >= 360 || parseNumber(epoch) === null || epoch.trim().length > 128) return null;
  return { axis_light_s, period_s, periastron_s: epoch.trim(), eccentricity: e, omega_deg };
}

function CorrectionForm({ source, sources, select }: Props) {
  const client = useQueryClient();
  const [method, setMethod] = useWorkspaceState(key + 'method', 'geocentric');
  const [ra, setRa] = useWorkspaceState(key + 'ra', '');
  const [dec, setDec] = useWorkspaceState(key + 'dec', '');
  const [axis, setAxis] = useWorkspaceState(key + 'axis', '');
  const [period, setPeriod] = useWorkspaceState(key + 'period', '');
  const [epoch, setEpoch] = useWorkspaceState(key + 'periastron', '');
  const [ecc, setEcc] = useWorkspaceState(key + 'eccentricity', '');
  const [omega, setOmega] = useWorkspaceState(key + 'omega', '');
  const [name, setName] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const { running, backendAvailable, runWithProgress, result, job, error, resultStale,
    resultIdentity, resultStatus, resultInputs } = useAnalysisRunner<Correction>('Photon timing correction');
  useEffect(() => {
    if (result && !resultStale) void client.invalidateQueries({ queryKey: EVENT_LISTS_QUERY_KEY });
  }, [result, resultStale, client]);
  const earth = method === 'geocentric';
  const params = earth ? skyPosition(ra, dec) : binaryOrbit(axis, period, epoch, ecc, omega);
  const problem = nameError(name) || (sources.some(row => row.name === name) ? 'Name already in use' : null);
  const enabled = backendAvailable && !running && params && !problem && source?.dataset_id &&
    source.n_events > 0 && source.n_events <= 1_000_000 && (earth || method === 'binary');
  const request = { event_list_name: source?.name, expected_dataset_id: source?.dataset_id,
    output_name: name, method, ...params };
  const inputs = { operation: 'pulsar_' + method, ...request };
  const available = result && !resultStale && sources.find(item => item.name === result.name && item.dataset_id === result.dataset_id);

  function correct() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<Correction>(
      () => apiClient.post<{ job_id: string }>('/api/pulsar/correct-times', { ...request, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const captured = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(captured)) setCancelError(response.message);
  }
  const field = (label: string, value: string, change: (text: string) => void) =>
    <TextField size="small" label={label} value={value} onChange={event => change(event.target.value)} />;
  return <Stack spacing={2} sx={{ py: 1 }}>
    <TextField select size="small" label="Timing correction" value={method} onChange={e => setMethod(e.target.value)}>
      <MenuItem value="geocentric">Geocentric TT to barycentric TDB</MenuItem>
      <MenuItem value="binary">Binary emission times</MenuItem>
    </TextField>
    {earth ? <>
      <Typography variant="body2">Requires TT times at Earth's centre. Enter fixed ICRS coordinates. ERFA EPV00 supplies geometric light time only. Spacecraft-local times require a position history.</Typography>
      {field('Right ascension (°)', ra, setRa)}
      {field('Declination (°)', dec, setDec)}
    </> : <>
      <Typography variant="body2">Requires Solar System barycentric TDB. Use a fixed Keplerian orbit with eccentricity from 0 to below 1. Relativistic delays and orbital evolution are omitted.</Typography>
      {field('Projected semimajor axis (light seconds)', axis, setAxis)}
      {field('Orbital period (s)', period, setPeriod)}
      {field('Periastron since MJDREF (TDB s)', epoch, setEpoch)}
      {field('Eccentricity', ecc, setEcc)}
      {field('Argument of periastron (°)', omega, setOmega)}
    </>}
    <Typography variant="body2">Use angles from 0° to below 360° and declination from −90° to 90°. Photon times and GTIs are corrected together. Review the search epoch after changing clocks.</Typography>
    <TextField label="Corrected event list name" size="small" value={name} onChange={e => setName(e.target.value)}
      error={!!(name && problem)} helperText={problem ?? 'The original event list is preserved.'} />
    {!source && <Alert severity="info">Select the input event list above.</Alert>}
    <Button variant="outlined" disabled={!enabled} onClick={correct}>Correct photon times</Button>
    {running && <>
      <LinearProgress aria-label="Timing correction progress" />
      <Typography role="status">{job?.progress_message || 'Preparing timing correction'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel timing correction</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result && <>
      <Typography variant="body2">{result.name} · {result.n_events.toLocaleString()} events · {result.timesys.toUpperCase()} / {result.timeref.toUpperCase()}</Typography>
      <Typography variant="body2">Time change including GTI edges (s) · {result.minimum_delta_s} to {result.maximum_delta_s}</Typography>
      {result.warnings.map(message => <Alert key={message} severity="warning">{message}</Alert>)}
      <Button disabled={!available || running || source?.dataset_id === result.dataset_id} onClick={() => available && select(available)}>Use corrected event list</Button>
    </>}
  </Stack>;
}

export default function TimingCorrections(props: Props) {
  const [open, setOpen] = useState(false);
  return <Stack component="section" aria-label="Timing corrections">
    <Button aria-expanded={open} onClick={() => setOpen(!open)}>Timing corrections</Button>
    <Collapse in={open} mountOnEnter><CorrectionForm {...props} /></Collapse>
  </Stack>;
}
