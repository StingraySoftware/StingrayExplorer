import { useState } from 'react';
import { Alert, Button, Card, CardContent, Checkbox, Collapse, FormControlLabel, LinearProgress, MenuItem,
  Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { apiClient } from '@/api/client';
import type { EventListSummary } from '@/api/dataApi';
import { jobApi } from '@/api/jobApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import type { PulsarFoldRequest } from '@/types/pulsar';
import { parseNumber } from '@/utils/numbers';

const key = 'Pulsar/Bands:';
interface Measurement {
  axis: string;
  band_low: number[];
  band_high: number[];
  photons: number[];
  pulsed_fraction: (number | null)[];
  upper_bound: (number | null)[];
  confidence: number;
  exposure: number[];
  profiles: number[][];
  warnings: string[];
}

interface Props {
  source?: EventListSummary;
  draft: PulsarFoldRequest | null;
  isCurrent: () => boolean;
}

export function bandEdges(raw: string, axis: string) {
  const values = raw.split(',');
  if (values.length < 2 || values.length > 65 || !['pi', 'energy'].includes(axis)) return null;
  const edges: number[] = [];
  for (const token of values) {
    const n = parseNumber(token);
    if (n === null || n < 0 || (edges.length && n <= edges[edges.length - 1]) ||
      (axis === 'pi' && !Number.isSafeInteger(n))) return null;
    edges.push(n);
  }
  return edges;
}

function format(value: number | null) {
  return value === null ? 'Unavailable' : (100 * value).toFixed(3) + '%';
}

function Bands({ source, draft, isCurrent }: Props) {
  const [axis, setAxis] = useWorkspaceState(key + 'axis', 'energy');
  const [keV, setKeV] = useWorkspaceState(key + 'energy', '0.5, 2, 4, 10');
  const [pi, setPi] = useWorkspaceState(key + 'pi', '');
  const [confidence, setConfidence] = useWorkspaceState(key + 'confidence', '0.95');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [confirmed, setConfirmed] = useState('');
  const [cancelError, setCancelError] = useState('');
  const runner = useAnalysisRunner<Measurement>('Pulsed fractions by band');
  const { job, result, resultIdentity, resultStatus, resultInputs, error, running, backendAvailable } = runner;
  const energy = axis === 'energy';
  const raw = energy ? keV : pi;
  const edges = bandEdges(raw, axis);
  const missing = energy ? source?.has_energy === false : source?.has_pi === false;
  const level = parseNumber(confidence);
  const validLevel = level !== null && level >= 0.5 && level <= 0.9999;
  const parameters = { ...draft, edges, axis };
  delete parameters.output_name;
  const confirmation = JSON.stringify(parameters);
  const fixed = confirmed === confirmation;
  const request = { ...parameters, ...storeAsParam(output), fixed_model: fixed, ...(fixed ? { confidence: level } : {}) };
  const inputs = { operation: 'pulsed_fraction', ...request };
  const ready = source?.dataset_id && source.n_events > 0 && source.n_events <= 1_000_000 &&
    backendAvailable && draft && edges && (!fixed || validLevel) && !missing && !running && !storeAsError(output);

  function measure() {
    if (!ready || !isCurrent()) return;
    setCancelError('');
    void runner.runWithProgress(onJob => runBackgroundAnalysis<Measurement>(
      () => apiClient.post<{ job_id: string }>('/api/pulsar/pulsed-fraction', { ...request, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }

  return <Stack spacing={2} sx={{ mt: 2 }}>
    <Typography variant="body2">Use the current event list, timing solution and phase bins in the folding form. Each band includes its lower edge and excludes its upper edge. The fraction is the difference between peak and minimum rates divided by their sum.</Typography>
    <TextField select label="Band coordinate" size="small" value={axis} onChange={event => setAxis(event.target.value)}>
      <MenuItem value="energy">Energy (keV)</MenuItem><MenuItem value="pi">PI channel</MenuItem>
    </TextField>
    <TextField label={energy ? 'Band edges (keV)' : 'PI channel edges'} size="small" value={raw}
      onChange={event => (energy ? setKeV : setPi)(event.target.value)} error={!edges}
      helperText={'Enter 2–65 increasing nonnegative ' + (energy ? 'energies' : 'integer channels') + ' separated by commas.'} />
    {missing && <Alert severity="warning">The selected observation has no {energy ? 'energy' : 'PI'} column.</Alert>}
    {!draft && <Alert severity="warning">Complete the timing fields in the folding form first.</Alert>}
    <FormControlLabel control={<Checkbox checked={request.fixed_model}
      onChange={event => setConfirmed(event.target.checked ? confirmation : '')} />}
      label="I chose the timing solution and bands in advance and assume independent Poisson photons" />
    {request.fixed_model && <TextField label="Simultaneous confidence level" size="small" value={confidence}
      onChange={event => setConfidence(event.target.value)}
      error={!validLevel} helperText="0.5–0.9999. Quantized clocks and incomplete exposure prevent limits." />}
    <StoreAsField value={output} onChange={setOutput} />
    <Button variant="contained" disabled={!ready} onClick={measure}>Measure pulsed fractions</Button>
    {running && <>
      <LinearProgress aria-label="Pulsed fraction progress" />
      <Typography role="status">{job?.progress_message || 'Preparing profiles'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel band measurement</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    <StoredResultNotice kind="pulsed_fraction" name={resultInputs?.output_name}
      resultId={resultIdentity?.resultId} stale={runner.resultStale} backendAvailable={backendAvailable} />
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result?.warnings.map((message, index) => <Alert severity="warning" key={index}>{message}</Alert>)}
    {result && <TableContainer>
      <Table size="small" aria-label="Pulsed fraction measurements">
        <TableHead><TableRow><TableCell>Band ({result.axis === 'energy' ? 'keV' : 'PI'})</TableCell>
          <TableCell>Photons</TableCell><TableCell>Pulsed fraction</TableCell>
          <TableCell>{Number((100 * result.confidence).toFixed(6))}% upper bound</TableCell></TableRow></TableHead>
        <TableBody>{result.band_low.map((low, i) => <TableRow key={i}>
          <TableCell>[{low}, {result.band_high[i]})</TableCell>
          <TableCell>{result.photons[i]}</TableCell>
          <TableCell>{format(result.pulsed_fraction[i])}</TableCell>
          <TableCell>{format(result.upper_bound[i])}</TableCell>
        </TableRow>)}</TableBody>
      </Table>
    </TableContainer>}
  </Stack>;
}

export default function PulsedFraction(props: Props) {
  const [open, setOpen] = useWorkspaceState(key + 'expanded', false, { presentation: true });
  return <Card variant="outlined" component="section" aria-label="Pulsed fraction by band">
    <CardContent>
      <Button aria-expanded={open} onClick={() => setOpen(!open)}>Pulsed fraction by band</Button>
      <Collapse in={open} mountOnEnter><Bands {...props} /></Collapse>
    </CardContent>
  </Card>;
}
