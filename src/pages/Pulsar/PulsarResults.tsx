import { useMemo } from 'react';
import { Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Card, CardContent, Chip, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import type { Data } from 'plotly.js';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import PlotlyChart from '@/components/plots/PlotlyChart';
import Image2DPlot from '@/components/plots/kit/Image2DPlot';
import type { AnalysisResultIdentity as ResultIdentity, AnalysisResultStatus } from '@/hooks/useAnalysisRunner';
import type { PulsarCandidate, PulsarFoldArrays, PulsarSearchView, PulsarView } from '@/types/pulsar';
import { PULSAR_WORKSPACE_KEYS, type PulsarOperation } from '@/api/pulsarSession';

const number = (value: number | null | undefined): string => typeof value === 'number' && Number.isFinite(value) ? value.toPrecision(7) : 'Unavailable';
const count = (value: number): string => value.toLocaleString();
const recordedNumber = (value: unknown): number | null => typeof value === 'number' && Number.isFinite(value) ? value : null;
const probability = (value: number | null | undefined): string => value === 0 ? 'Underflow (stored 0)' : number(value);
const metadata = (value: unknown): string => value === null || value === undefined || value === '' ? 'Unknown / not declared' : typeof value === 'string' ? value : JSON.stringify(value);
const REGIONS: Record<PulsarOperation, string> = { search: 'Pulsar search result', fold: 'Pulsar folding result', phaseogram: 'Pulsar phaseogram result' };

function candidateInference(result: PulsarSearchView, candidate: PulsarCandidate, field: string): unknown {
  const values = result.inference[field];
  if (!Array.isArray(values)) return null;
  // Candidates retain original grid indices. Inference arrays follow the same
  // bounded projection as the displayed frequencies, including each candidate.
  const position = result.display.frequency_indices?.indexOf(candidate.index) ?? candidate.index;
  return position >= 0 && position < values.length ? values[position] : null;
}

interface Props {
  operation: PulsarOperation;
  result: PulsarView;
  inputs: Readonly<Record<string, unknown>> | null;
  currentInputs: Readonly<Record<string, unknown>> | null;
  identity: ResultIdentity | null;
  status: AnalysisResultStatus;
  warnings: string[];
  cancelled: boolean;
  canHandoff: boolean;
  handoff?: (operation: 'fold' | 'phaseogram', frequency: number) => void;
}

function FoldProfile({ arrays, workspaceKey }: { arrays: PulsarFoldArrays; workspaceKey: string }) {
  const data = useMemo<Data[]>(() => [{
    x: arrays.phase_centers, y: arrays.rate.map((value, index) => arrays.valid_exposure[index] ? value : null), type: 'scatter', mode: 'lines+markers',
    name: 'Exposure-corrected rate', connectgaps: false,
    error_y: { type: 'data', array: arrays.rate_error.map((value) => value ?? 0), visible: true },
    line: { color: '#00d4aa' },
  }], [arrays]);
  return <>
    <Box role="img" aria-label="Folded pulse profile"><PlotlyChart workspaceKey={`${workspaceKey}:profilePlot`} data={data} height={380}
      layout={{ xaxis: { title: { text: 'Pulse phase (cycles)' }, range: [0, 1] }, yaxis: { title: { text: 'Count rate (counts/s)' } } }} /></Box>
    <Typography variant="body2">Counts and exposure are preserved separately. Phase bins without exposure have missing rates and are omitted from the curve. Recorded rate uncertainties accompany the profile.</Typography>
    <Box sx={{ overflowX: 'auto', maxHeight: 320 }}><Table size="small" stickyHeader aria-label="Pulse profile numerical values"><TableHead><TableRow>
      <TableCell>Phase</TableCell><TableCell>Counts</TableCell><TableCell>Exposure (s)</TableCell><TableCell>Rate (counts/s)</TableCell><TableCell>Rate uncertainty</TableCell>
    </TableRow></TableHead><TableBody>{arrays.phase_centers.map((phase, index) => <TableRow key={index}>
      <TableCell>{number(phase)}</TableCell><TableCell>{count(arrays.counts[index])}</TableCell><TableCell>{number(arrays.exposure[index])}</TableCell>
      <TableCell>{number(arrays.valid_exposure[index] ? arrays.rate[index] : null)}</TableCell><TableCell>{number(arrays.valid_exposure[index] ? arrays.rate_error[index] : null)}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
  </>;
}

export default function PulsarResults({ operation, result, inputs, currentInputs, identity, status, warnings, cancelled, canHandoff, handoff }: Props) {
  const workspaceKey = PULSAR_WORKSPACE_KEYS[operation];
  const searchData = useMemo<Data[]>(() => result.kind === 'pulsar_search' ? [{
    x: result.arrays.frequencies, y: result.arrays.statistics, type: 'scattergl', mode: 'lines+markers',
    marker: { size: 3 }, line: { color: '#00d4aa' }, name: 'Recorded search statistic',
  }] : [], [result]);
  const calibration = result.inference.calibration as Record<string, unknown> | undefined;
  const messages = [...new Set([...result.warnings, ...warnings])];
  const frequency = typeof result.settings.effective.frequency === 'number' ? result.settings.effective.frequency : null;
  const verified = result.display.full_record_verified;
  const localProbability = recordedNumber(Array.isArray(result.inference.local_p_values) ? result.inference.local_p_values[0] : null);
  const localLogProbability = recordedNumber(Array.isArray(result.inference.local_log_p_values) ? result.inference.local_log_p_values[0] : null);
  return <Card variant="outlined" component="section" role="region" aria-label={REGIONS[operation]}><CardContent><Stack spacing={2}>
    <Typography variant="h6">Recorded {operation === 'search' ? 'period search' : operation === 'fold' ? 'pulse profile' : 'phaseogram'}: {result.name}</Typography>
    <AnalysisResultIdentity
      exportType={result.display.export_full_product_available ? 'analysis_result' : undefined}
      inputs={inputs} currentInputs={currentInputs} identity={identity} status={status} result={result} latestRequestCancelled={cancelled} />
    {status === 'stale' ? <Alert severity="info">Read-only Pulsar snapshot. Recorded results and drafts are restored without searching or folding again.</Alert> : null}
    {!verified ? <Alert severity="warning">Historical display snapshot: its complete numerical product is unavailable or unverified.</Alert> : null}
    {!result.display.export_full_product_available ? <Alert severity="warning">Full numerical export requires the matching stored product. This display snapshot cannot substitute for it.</Alert> : null}
    <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}>
      <Chip label={verified ? 'Full product verified' : 'Historical preview'} variant="outlined" color={verified ? 'success' : 'warning'} />
      <Chip label={`Source: ${result.source_event_list.name}`} />
      <Chip label={`${count(result.input_snapshot.event_count)} source photons`} />
      {frequency !== null ? <Chip label={`${number(frequency)} Hz`} /> : null}
    </Stack>
    <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>Source ID: {result.source_event_list.result_id} · Reference epoch: {result.settings.effective.reference_time} seconds relative to the input MJD reference.</Typography>
    <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>Input time system: {metadata(result.input_snapshot.metadata.timesys)} · Time reference: {metadata(result.input_snapshot.metadata.timeref)} · MJD reference: {metadata(result.input_snapshot.metadata.mjdref)} · Ephemeris: {metadata(result.input_snapshot.metadata.ephem)}</Typography>
    {'spin_ephemeris' in result.settings.requested && result.settings.requested.spin_ephemeris && <Box>
      <Typography variant="subtitle2">Applied spin ephemeris</Typography>
      <Typography component="pre" variant="body2" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
        {result.settings.requested.spin_ephemeris}
      </Typography>
    </Box>}
    {result.settings.effective.fdot || result.settings.effective.fddot ? <Typography variant="body2">
      Fixed spin derivatives at the reference epoch are {result.settings.effective.fdot ?? 0} Hz/s and {result.settings.effective.fddot ?? 0} Hz/s².
    </Typography> : null}
    <Alert severity="info">These calculations use the recorded input clock and timing metadata. Searching and folding apply no further barycentric or binary-orbit corrections.</Alert>
    {messages.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}

    {result.kind === 'pulsar_search' ? <>
      <Typography variant="subtitle1">Frequency search</Typography>
      <Box role="img" aria-label="Pulsar search statistic"><PlotlyChart workspaceKey={`${workspaceKey}:searchPlot`} data={searchData} height={390}
        layout={{ xaxis: { title: { text: 'Trial frequency (Hz)' } }, yaxis: { title: { text: result.settings.effective.method === 'h_test' ? 'H statistic' : result.settings.effective.method === 'z2_n' ? 'Unbinned Z²ₙ statistic' : 'Epoch-folding statistic' } } }} /></Box>
      <Typography variant="caption">Search display: {count(result.arrays.frequencies.length)} of {count(result.display.original_frequency_count ?? result.arrays.frequencies.length)} original frequency samples, including recorded candidates. This is an index-selected preview; no scientific rebinning is applied.</Typography>
      {calibration && result.inference.global_probability_status === 'conditional_monte_carlo_grid_maximum' ? <Alert severity="info">
        Search-wide false-alarm probability {probability(recordedNumber(result.inference.global_p_value))} for the grid maximum.
        {' '}{metadata(calibration.exceedances)} of {metadata(calibration.simulations)} simulations matched or exceeded it.
        {' '}Resolution {probability(recordedNumber(calibration.resolution))} with the plus-one estimate. Seed {metadata(calibration.seed)}.
      </Alert> : <Alert severity="warning">Search-wide false-alarm probability is not calibrated for this search. Local probabilities apply only under their recorded exposure and count assumptions. An oversampled frequency grid does not define that many independent trials.</Alert>}
      {result.refinement?.status === 'fitted' ? <Stack spacing={1}>
        <Typography variant="subtitle1">Refined peak</Typography>
        <Typography variant="body2">Frequency {result.refinement.frequency} Hz. Conditional standard error {number(result.refinement.frequency_error)} Hz. Z²ₙ {number(result.refinement.statistic)}.</Typography>
        <Button size="small" disabled={!canHandoff} onClick={() => result.refinement?.status === 'fitted' && handoff?.('fold', result.refinement.frequency)}>Fold refined peak</Button>
      </Stack> : result.refinement ? <Alert severity="info">{{
        grid_edge: 'The strongest peak is at the grid edge. Extend the frequency range before fitting.',
        sparse_profile: 'Local fitting requires at least 50 selected photons.',
        underresolved_grid: 'Increase the frequency sample count to resolve the highest harmonic.',
        unbracketed: 'Neighboring frequencies do not bracket a local peak. Try a finer grid.',
      }[result.refinement.status]}</Alert> : null}
      <Typography variant="subtitle1">Search candidates</Typography>
      <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Period search candidates"><TableHead><TableRow>
        <TableCell>Rank</TableCell><TableCell>Original grid index</TableCell><TableCell>Frequency (Hz)</TableCell><TableCell>Statistic</TableCell>{result.arrays.selected_harmonics ? <TableCell>Selected harmonics</TableCell> : null}<TableCell>Local probability</TableCell><TableCell>Local ln(p)</TableCell><TableCell>Reference status</TableCell><TableCell>Inspect</TableCell>
      </TableRow></TableHead><TableBody>{result.candidates.map((candidate, index) => <TableRow key={candidate.index}>
        <TableCell>{index + 1}</TableCell><TableCell>{candidate.index}</TableCell><TableCell>{number(candidate.frequency)}</TableCell><TableCell>{number(candidate.statistic)}</TableCell>
        {result.arrays.selected_harmonics ? <TableCell>{result.arrays.selected_harmonics[result.display.frequency_indices?.indexOf(candidate.index) ?? candidate.index]}</TableCell> : null}
        <TableCell>{probability(candidate.local_p_value)}</TableCell>
        <TableCell>{number(recordedNumber(candidate.local_log_p_value) ?? recordedNumber(candidateInference(result, candidate, 'local_log_p_values')))}</TableCell>
        <TableCell sx={{ maxWidth: 200, overflowWrap: 'anywhere' }}>{metadata(candidate.local_probability_status ?? candidateInference(result, candidate, 'local_probability_status'))}</TableCell>
        <TableCell><Stack direction="row" spacing={1}>
          <Button size="small" disabled={!canHandoff} onClick={() => handoff?.('fold', candidate.frequency)} aria-label={`Fold candidate ${index + 1}`}>Fold</Button>
          <Button size="small" disabled={!canHandoff} onClick={() => handoff?.('phaseogram', candidate.frequency)} aria-label={`Phaseogram candidate ${index + 1}`}>Phaseogram</Button>
        </Stack></TableCell>
      </TableRow>)}</TableBody></Table></Box>
      <Typography variant="caption">ln(p) is the natural logarithm of the local probability. Floating-point probability underflow is shown explicitly; its finite logarithmic value remains informative.</Typography>
    </> : <>
      <Typography variant="body2">Raw-profile epoch-folding statistic: {number(result.statistic)}. Local probability: {probability(localProbability)}. Local ln(p): {number(localLogProbability)}. Reference status: {metadata(Array.isArray(result.inference.local_probability_status) ? result.inference.local_probability_status[0] : null)}.</Typography>
      {result.kind === 'pulsar_phaseogram' ? <>
        <Typography variant="subtitle1">Pulse phase against time</Typography>
        <Box role="img" aria-label="Pulse phaseogram"><Image2DPlot workspaceKey={`${workspaceKey}:phaseogramPlot`}
          x={result.arrays.phase_centers} y={result.arrays.time_centers} z={result.arrays.rate_matrix.map((row, i) => row.map((value, j) => result.arrays.valid_exposure_matrix[i][j] ? value : null))}
          xTitle="Pulse phase (cycles)" yTitle="Time relative to reference epoch (s)" zTitle="Count rate (counts/s)" height={440} /></Box>
        <Typography variant="caption">Phaseogram display: {result.display.displayed_shape?.join(' × ')} cells. Counts, exposure, rates, errors and exact bin edges are preserved in the full product. Cells without exposure remain missing.</Typography>
        {result.arrival_times ? <>
          <Typography variant="subtitle1">Pulse arrival times</Typography>
          <Typography variant="body2">Times are offsets in seconds from the reference epoch. Cycle numbers follow the input timing solution.</Typography>
          <Box sx={{ maxHeight: 320, overflow: 'auto' }}><Table size="small" stickyHeader aria-label="Pulse arrival times">
            <TableHead><TableRow>{['Row', 'Cycle', 'Phase', 'Phase error', 'Offset (s)', 'Error (s)'].map(label => <TableCell key={label}>{label}</TableCell>)}</TableRow></TableHead>
            <TableBody>{result.arrival_times.map((row, i) => <TableRow key={i}>
              <TableCell>{i+1}</TableCell>
              {row.status === 'measured' ? <>
                <TableCell>{row.cycle}</TableCell><TableCell>{number(row.phase)}</TableCell><TableCell>{number(row.phase_error)}</TableCell>
                <TableCell>{row.time_offset}</TableCell><TableCell>{number(row.time_error)}</TableCell>
              </> : <TableCell colSpan={5}>{{
                no_exposure: 'No exposure', interrupted_window: 'Interrupted exposure', incomplete_phase: 'Missing phase coverage',
                weak_fundamental: 'Weak fundamental', unresolved_error: 'Timing error below clock precision',
                sparse_profile: 'Fewer than 50 photons', outside_row: 'Nearest cycle falls outside this interval',
              }[row.status]}</TableCell>}
            </TableRow>)}</TableBody>
          </Table></Box>
        </> : null}
        <Typography variant="subtitle1">Integrated pulse profile</Typography>
      </> : null}
      <FoldProfile arrays={result.arrays} workspaceKey={workspaceKey} />
      {result.kind === 'pulsar_fold' && frequency !== null ? <Button variant="outlined" disabled={!canHandoff} onClick={() => handoff?.('phaseogram', frequency)}>Open phaseogram</Button> : null}
    </>}

    <Accordion disableGutters elevation={0} variant="outlined"><AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography variant="body2">Timing, exposure and inference record</Typography></AccordionSummary>
      <AccordionDetails><Typography component="pre" variant="caption" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 360, overflowY: 'auto' }}>{JSON.stringify({
        source: result.source_event_list, source_metadata: result.input_snapshot.metadata, input_summary: result.input_summary,
        settings: result.settings, inference: result.inference, algorithm: result.algorithm, public_api_calls: result.public_api_calls,
      }, null, 2)}</Typography></AccordionDetails>
    </Accordion>
    {result.limitations.map((message) => <Typography key={message} variant="body2" color="text.secondary">{message}</Typography>)}
    <Typography variant="body2">{result.display.export_full_product_available
      ? 'Use Utilities → I/O Functionality → Export / conversion to select this stored result by identity. Full export preserves every scientific grid row or phaseogram cell, timing metadata and source snapshot.'
      : 'Only the bounded historical display is currently available.'}</Typography>
  </Stack></CardContent></Card>;
}
