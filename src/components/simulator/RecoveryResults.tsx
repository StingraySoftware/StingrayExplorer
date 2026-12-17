import { useMemo } from 'react';
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Card, CardContent, Chip,
  Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import type { Data } from 'plotly.js';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { RECOVERY_WORKSPACE_KEY } from '@/api/simulatorSession';
import type { InjectionRecoveryView, RecoveryMetric } from '@/types/simulator';
import { simulatorCount, simulatorNumber, type SimulatorResultProps } from './format';

const INJECTION_COLORS = ['#60a5fa', '#00d4aa', '#a78bfa', '#f472b6', '#22d3ee', '#fbbf24', '#fb7185', '#94a3b8'];

function metricEstimate(metric: RecoveryMetric, verified: boolean): string {
  if (!verified) return 'Unverified historical estimate';
  if (metric.unknown_trials > 0 || metric.estimate === null) return 'Withheld: unknown outcomes';
  return simulatorNumber(metric.estimate);
}

function metricInterval(metric: RecoveryMetric): string {
  return `${simulatorNumber(metric.interval[0])} … ${simulatorNumber(metric.interval[1])}`;
}

function fractionTraces(rows: Array<{ position: number; metric: RecoveryMetric }>, name: string, color: string, verified: boolean): Data[] {
  const intervalX: Array<number | null> = [];
  const intervalY: Array<number | null> = [];
  const pointX: number[] = [];
  const pointY: number[] = [];
  for (const { position, metric } of rows) {
    intervalX.push(position, position, null);
    intervalY.push(metric.interval[0], metric.interval[1], null);
    if (verified && metric.unknown_trials === 0 && metric.estimate !== null) {
      pointX.push(position); pointY.push(metric.estimate);
    }
  }
  return [
    { x: intervalX, y: intervalY, type: 'scatter', mode: 'lines', name: `${name}: 95% interval`, line: { color, width: 3 }, connectgaps: false },
    { x: pointX, y: pointY, type: 'scatter', mode: 'markers', name: `${name}: point estimate`, marker: { color, size: 8 }, showlegend: false },
  ];
}

/** Display full-record summaries and bounded score previews, never recompute an experiment. */
export default function RecoveryResults({ result, inputs, currentInputs, identity, status, warnings, latestRequestCancelled }: SimulatorResultProps<InjectionRecoveryView>) {
  const verified = result.display.full_record_verified === true;
  const thresholdAvailable = result.threshold.status === 'available' && result.threshold.value !== null;
  const allMetrics = [result.metrics.heldout_null, ...result.metrics.injected.flatMap((metric) => [metric, metric.localized_recovery])];
  const complete = verified && result.status === 'complete' && thresholdAvailable && allMetrics.every((metric) => metric.unknown_trials === 0 && metric.estimate !== null);
  const messages = [...new Set([...result.warnings, ...warnings])];
  const distributions = useMemo<Data[]>(() => {
    const groups = [
      { name: 'Calibration null', role: 0, injection: -1, color: '#94a3b8' },
      { name: 'Held-out null', role: 1, injection: -1, color: '#f59e0b' },
      ...result.effective_injection_rms.map((rms, index) => ({ name: `Injected rms ${String(rms)}`, role: 2, injection: index, color: INJECTION_COLORS[index % INJECTION_COLORS.length] })),
    ];
    return groups.map((group) => ({
      x: result.trials.lrt.filter((_, index) => result.trials.success[index] && result.trials.role[index] === group.role && result.trials.injection_index[index] === group.injection),
      type: 'histogram', nbinsx: 32, name: group.name, marker: { color: group.color }, opacity: 0.5,
    }));
  }, [result]);
  const scoreRange = useMemo<[number, number]>(() => [0, Math.max(1, result.threshold.value ?? 0, ...result.trials.lrt.filter((_, index) => result.trials.success[index])) * 1.05], [result]);
  const fractionData = useMemo<Data[]>(() => [
    ...fractionTraces([
      { position: -0.09, metric: result.metrics.heldout_null },
      ...result.metrics.injected.map((metric, index) => ({ position: index + 1 - 0.09, metric })),
    ], 'Threshold exceedance', '#60a5fa', verified),
    ...fractionTraces(result.metrics.injected.map((metric, index) => ({ position: index + 1 + 0.09, metric: metric.localized_recovery })), 'Localized recovery', '#00d4aa', verified),
  ], [result, verified]);
  const outcomeRows = [
    { key: 'heldout-null', label: 'Held-out null false positives', metric: result.metrics.heldout_null },
    ...result.metrics.injected.map((metric) => ({ key: `injection-${metric.injection_index}`, label: `Injected rms ${String(metric.qpo_rms)}`, metric })),
  ];
  const cohortLabels = ['Held-out<br>null', ...result.metrics.injected.map((metric) => `Injected rms<br>${String(metric.qpo_rms)}`)];
  const localizationTolerance = result.protocol.localization_tolerance_hz;

  return <Card variant="outlined" component="section" role="region" aria-label="Injection recovery result"><CardContent><Stack spacing={2}>
    <Typography variant="h6">Recorded recovery: {result.name}</Typography>
    <AnalysisResultIdentity
      exportType={result.display.export_full_product_available ? 'analysis_result' : undefined}
      inputs={inputs} currentInputs={currentInputs} identity={identity} status={status}
      result={result} latestRequestCancelled={latestRequestCancelled} />
    {status === 'stale' ? <Alert severity="info">Read-only injection-recovery snapshot. Recorded trials, threshold and summaries are preserved without generating or fitting new realizations.</Alert> : null}
    {!verified ? <Alert severity="warning">Historical recovery preview: the full experiment is unavailable or unverified. Recorded threshold and interval values are provisional, and verified recovery estimates are withheld.</Alert> : null}
    {!result.display.export_full_product_available ? <Alert severity="warning">Only a display snapshot is available. Full trial and trajectory export requires the matching stored recovery product.</Alert> : null}
    <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}>
      <Chip variant="outlined" color={complete ? 'success' : 'warning'} sx={{ borderColor: complete ? 'success.main' : 'warning.main' }} label={complete ? 'Complete recovery experiment' : 'Qualified recovery experiment'} />
      <Chip label={`${simulatorCount(result.display.original_trials)} requested trials`} />
      <Chip label={`${simulatorCount(result.threshold.calibration_trials)} calibration trials`} />
    </Stack>
    <Typography>Source observation: {result.parent_observation.name}</Typography>
    <Typography variant="caption" sx={{ overflowWrap: 'anywhere' }}>Source observation ID: {result.parent_observation.result_id}</Typography>
    {messages.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
    <Typography variant="body2">Calibration-null, held-out-null and injected cohorts use separate seeded realizations with the captured observing window and fit/search controls. Null trials set the oscillator rms to zero. The source example is not reused as an experimental trial.</Typography>

    <Typography variant="subtitle1">Frozen calibration threshold</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Recovery calibration threshold"><TableHead><TableRow>
      <TableCell>Requested alpha</TableCell><TableCell>Successful / requested calibration fits</TableCell><TableCell>Upper rank</TableCell><TableCell>Likelihood threshold</TableCell><TableCell>Marginal exchangeability bound</TableCell>
    </TableRow></TableHead><TableBody><TableRow>
      <TableCell>{simulatorNumber(result.threshold.alpha)}</TableCell><TableCell>{result.threshold.successful_trials} / {result.threshold.calibration_trials}</TableCell>
      <TableCell>{result.threshold.rank}</TableCell><TableCell>{thresholdAvailable ? simulatorNumber(result.threshold.value) : 'Unavailable'}</TableCell><TableCell>{simulatorNumber(result.threshold.exchangeability_bound)}</TableCell>
    </TableRow></TableBody></Table></Box>
    {!thresholdAvailable ? <Alert severity="warning">The calibration threshold is unavailable: {result.threshold.reason ?? 'At least one required calibration score is unknown.'} Trial realizations remain recorded. Recovery decisions are unknown and point estimates are withheld.</Alert> : <Typography variant="body2">A detection requires a likelihood improvement strictly greater than the frozen threshold; ties are not detections. The exchangeability bound averages over repeated calibration and null realizations. It does not guarantee the conditional false-positive rate of this particular threshold.</Typography>}
    <Box role="img" aria-label="Recovery likelihood statistics"><PlotlyChart workspaceKey={`${RECOVERY_WORKSPACE_KEY}:scorePlot`} data={distributions} height={440}
      layout={{ barmode: 'overlay', showlegend: true, margin: { l: 64, r: 24, t: 30, b: 160 }, legend: { orientation: 'h', y: -0.28, yanchor: 'top' },
        xaxis: { title: { text: 'Likelihood improvement', standoff: 14 }, range: scoreRange }, yaxis: { title: { text: 'Displayed successful trials' } },
        shapes: thresholdAvailable ? [{ type: 'line', x0: result.threshold.value!, x1: result.threshold.value!, y0: 0, y1: 1, yref: 'paper', line: { color: '#f59e0b', width: 2, dash: 'dash' } }] : [],
        annotations: thresholdAvailable ? [{ x: result.threshold.value!, y: 1, yref: 'paper', text: verified ? 'Frozen threshold: strict >' : 'Recorded threshold: unverified', showarrow: false, yshift: 12 }] : [] }} /></Box>
    <Typography variant="caption">Score histograms use only successful fits from the bounded trial preview. The threshold uses the complete calibration cohort. Held-out null and injected cohorts do not participate in selecting it.</Typography>

    <Typography variant="subtitle1">{verified ? 'Held-out outcomes' : 'Provisional recorded outcomes'}</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Recovery outcome summaries"><TableHead><TableRow>
      <TableCell>Cohort</TableCell><TableCell>Exceedances / requested trials</TableCell><TableCell>Unknown decisions</TableCell><TableCell>Fraction</TableCell><TableCell>95% interval</TableCell>
    </TableRow></TableHead><TableBody>{outcomeRows.map(({ key, label, metric }) => <TableRow key={key}>
      <TableCell>{label}</TableCell><TableCell>{metric.detections} / {metric.total_trials}</TableCell><TableCell>{metric.unknown_trials}</TableCell><TableCell>{metricEstimate(metric, verified)}</TableCell><TableCell>{metricInterval(metric)}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
    <Typography variant="subtitle1">Localized injection recovery</Typography>
    <Typography variant="body2">Localized recovery additionally requires the fitted centroid to lie within the declared tolerance of the injected latent centroid, {simulatorNumber(result.recipe.effective.qpo_frequency)} Hz. {typeof localizationTolerance === 'number' ? `The recorded tolerance is ${simulatorNumber(localizationTolerance)} Hz.` : 'The effective tolerance is recorded in the protocol below.'} This reference does not make the generator width or rms an exact fitted-Lorentzian truth.</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Localized recovery summaries"><TableHead><TableRow>
      <TableCell>Injected component rms</TableCell><TableCell>Localized / requested trials</TableCell><TableCell>Unknown decisions</TableCell><TableCell>Localized fraction</TableCell><TableCell>95% interval</TableCell>
    </TableRow></TableHead><TableBody>{result.metrics.injected.map((metric) => <TableRow key={metric.injection_index}>
      <TableCell>{String(metric.qpo_rms)}</TableCell><TableCell>{metric.localized_recovery.detections} / {metric.localized_recovery.total_trials}</TableCell>
      <TableCell>{metric.localized_recovery.unknown_trials}</TableCell><TableCell>{metricEstimate(metric.localized_recovery, verified)}</TableCell><TableCell>{metricInterval(metric.localized_recovery)}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
    <Box role="img" aria-label="Recovery fractions"><PlotlyChart workspaceKey={`${RECOVERY_WORKSPACE_KEY}:fractionPlot`} data={fractionData} height={420}
      layout={{ showlegend: true, margin: { l: 64, r: 24, t: 24, b: 140 }, legend: { orientation: 'h', y: -0.3, yanchor: 'top' },
        xaxis: { title: { text: 'Experiment cohort', standoff: 14 }, tickmode: 'array', tickvals: cohortLabels.map((_, index) => index), ticktext: cohortLabels, range: [-0.5, cohortLabels.length - 0.5], automargin: true },
        yaxis: { title: { text: verified ? 'Conditional fraction' : 'Recorded provisional interval' }, range: [-0.03, 1.03] } }} /></Box>
    <Typography variant="body2">Dots show point estimates only when the full record is verified and every requested outcome in that cohort is known. Intervals retain unknown outcomes in the denominator using conservative Clopper–Pearson bounds. Each cohort’s 95% interval is pointwise and conditional on this frozen calibration threshold; it excludes calibration-threshold variability and does not provide simultaneous coverage across injection levels. Zero observed exceedances do not establish zero probability.</Typography>
    <Typography variant="caption">Display projection: {simulatorCount(result.trials.index.length)} of {simulatorCount(result.display.original_trials)} trials; {simulatorCount(result.axes.time.length)} of {simulatorCount(result.display.original_bins)} time bins; {simulatorCount(result.axes.freq.length)} of {simulatorCount(result.display.original_frequency_bins)} frequency bins. Full trajectories and fitted-parameter matrices are not rendered here.</Typography>

    {result.failures.length > 0 ? <Accordion disableGutters elevation={0} sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography variant="body2">Recorded failed-trial preview ({result.failures.length} displayed)</Typography></AccordionSummary>
      <AccordionDetails><Box sx={{ overflowX: 'auto', maxHeight: 300 }}><Table size="small" aria-label="Recovery failed trials"><TableHead><TableRow><TableCell>Trial index</TableCell><TableCell>Stage</TableCell><TableCell>Reason</TableCell></TableRow></TableHead><TableBody>
        {result.failures.map((failure) => <TableRow key={failure.index}><TableCell>{failure.index}</TableCell><TableCell>{failure.stage}</TableCell><TableCell>{failure.message}</TableCell></TableRow>)}
      </TableBody></Table></Box></AccordionDetails>
    </Accordion> : null}
    <Accordion disableGutters elevation={0} sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography variant="body2">Recorded recovery protocol</Typography></AccordionSummary>
      <AccordionDetails><Typography component="pre" variant="caption" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflowY: 'auto' }}>{JSON.stringify(result.protocol, null, 2)}</Typography></AccordionDetails>
    </Accordion>
    {result.limitations.map((message) => <Typography key={message} variant="body2" color="text.secondary">{message}</Typography>)}
    <Typography variant="body2">These rates measure this generator, observing window and declared fitting procedure. {result.display.export_full_product_available
      ? 'Use Utilities → I/O Functionality → Export / conversion to export the matching full recovery product by identity, including every requested realization, failure, trajectory and recorded RNG state.'
      : 'This historical preview cannot substitute for the full trial and trajectory record during scientific export.'}</Typography>
  </Stack></CardContent></Card>;
}
