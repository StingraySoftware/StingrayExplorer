import { useMemo } from 'react';
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Card, CardContent, Chip,
  Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import type { Data } from 'plotly.js';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import PlotlyChart from '@/components/plots/PlotlyChart';
import type { AssessmentTail, PSDAssessmentView } from '@/api/assessmentApi';
import { PSD_ASSESSMENT_WORKSPACE_KEY } from '@/api/assessmentSession';
import type { AnalysisResultIdentity as ResultIdentity, AnalysisResultStatus } from '@/hooks/useAnalysisRunner';

const assessmentNumber = (value: number | null | undefined): string =>
  typeof value === 'number' && Number.isFinite(value) ? value.toPrecision(6) : 'Unavailable';

interface Props {
  result: PSDAssessmentView;
  inputs: Readonly<Record<string, unknown>> | null;
  currentInputs: Record<string, unknown>;
  identity: ResultIdentity | null;
  status: AnalysisResultStatus;
  warnings: string[];
  latestRequestCancelled: boolean;
}

function estimateText(tail: AssessmentTail, verified: boolean): string {
  if (!verified) return 'Unverified historical estimate';
  if (tail.estimate === null || tail.failed_trials > 0) return 'Withheld: failed trial fits';
  if (tail.exceedances === 0) return 'No exceedances; inspect the upper bound';
  return assessmentNumber(tail.estimate);
}

/** All tail counts and intervals describe the complete retained trial record. */
export default function PSDAssessmentResults({ result, inputs, currentInputs, identity, status, warnings, latestRequestCancelled }: Props) {
  const verified = result.display.full_calibration_verified === true;
  const complete = verified && result.status === 'complete' && result.tail.lrt.failed_trials === 0 && result.tail.highest_outlier.failed_trials === 0;
  const messages = [...new Set([...result.warnings, ...warnings])];
  const modelData = useMemo<Data[]>(() => [
    { x: result.freq, y: result.power, type: 'scattergl', mode: 'markers', name: 'Observed powers', marker: { size: 3, color: '#cbd5e1' } },
    { x: result.freq, y: result.observed.null_fit.model_power, type: 'scatter', mode: 'lines', name: 'Refitted null continuum', line: { width: 2, color: '#00d4aa' } },
    { x: result.freq, y: result.observed.alternative_fit.model_power, type: 'scatter', mode: 'lines', name: 'Refitted continuum plus Lorentzian', line: { width: 2, color: '#60a5fa' } },
  ], [result]);
  const lrtData = useMemo<Data[]>(() => [{
    x: result.trials.lrt.filter((_, index) => result.trials.success[index]),
    type: 'histogram', nbinsx: 32, name: 'Displayed successful trials', marker: { color: '#00d4aa' },
  }], [result]);
  const outlierData = useMemo<Data[]>(() => [{
    x: result.trials.highest_outlier.filter((_, index) => result.trials.success[index]),
    type: 'histogram', nbinsx: 32, name: 'Displayed successful trials', marker: { color: '#60a5fa' },
  }], [result]);
  const lrtRange = useMemo<[number, number]>(() => [0, Math.max(1, result.observed.lrt, ...result.trials.lrt.filter((_, index) => result.trials.success[index])) * 1.05], [result]);
  const outlierRange = useMemo<[number, number]>(() => [0, Math.max(1, result.observed.highest_outlier, ...result.trials.highest_outlier.filter((_, index) => result.trials.success[index])) * 1.05], [result]);
  const fitRows = [
    { label: 'Null continuum', value: result.observed.null_fit },
    { label: 'Continuum plus Lorentzian', value: result.observed.alternative_fit },
  ];
  const lrtLabel = '2 × Δ log likelihood';
  const outlierScale = `2 × ${result.m} × power / fitted continuum`;
  const tailRows = [
    { label: lrtLabel, value: result.tail.lrt },
    { label: 'Highest normalized outlier', value: result.tail.highest_outlier },
  ];
  const centroid = result.observed.alternative_fit.parameters.find((row) => row.name === 'lorentzian_frequency');
  const width = result.observed.alternative_fit.parameters.find((row) => row.name === 'lorentzian_fwhm');
  const rangeText = (row: typeof centroid) => !row ? 'unavailable' : row.fixed
    ? `${assessmentNumber(row.value)} Hz (fixed)`
    : `${assessmentNumber(row.lower)}–${assessmentNumber(row.upper)} Hz`;

  return <Card variant="outlined" component="section" role="region" aria-label="PSD assessment result"><CardContent><Stack spacing={2}>
    <Typography variant="h6">Recorded assessment: {result.name}</Typography>
    <AnalysisResultIdentity
      exportType={result.display.export_full_trials_available ? 'analysis_result' : undefined}
      inputs={inputs} currentInputs={currentInputs} identity={identity} status={status}
      result={result} latestRequestCancelled={latestRequestCancelled} />
    {status === 'stale' ? <Alert severity="info">Read-only assessment snapshot. Recorded comparisons and calibration results are preserved without fitting or simulating again.</Alert> : null}
    {!result.display.export_full_trials_available ? <Alert severity="warning">Only a display snapshot is available. Full-trial export requires the matching stored assessment product.</Alert> : null}
    {!verified ? <Alert severity="warning">Historical preview: the complete calibration trials are unavailable or unverified. Recorded tail summaries are provisional and cannot establish a verified assessment.</Alert> : null}
    <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}>
      <Chip variant="outlined" color={complete ? 'success' : 'warning'} sx={{ borderColor: complete ? 'success.main' : 'warning.main' }} label={complete ? 'Complete conditional calibration' : 'Qualified assessment'} />
      <Chip label={`${result.display.original_trials.toLocaleString()} simulation trials`} />
      <Chip label={`${result.tail.lrt.failed_trials.toLocaleString()} failed trial fits`} />
    </Stack>
    <Alert severity={complete ? 'info' : 'warning'}>{!verified
      ? 'The full stored trial record is required to verify this calibration. Preview plots and saved metadata alone do not establish its tail probabilities.'
      : complete
      ? 'Every requested trial completed the declared refit procedure. Tail probabilities are posterior-predictive checks conditional on the null model, its priors and the recorded search.'
      : 'One or more trial fits failed. Point tail estimates are withheld; interval bounds retain failed trials as unknown outcomes. The failed trials were not silently discarded.'}</Alert>
    <Typography>Null fit: {result.null_fit.name}</Typography>
    <Typography>Alternative fit: {result.alternative_fit.name}</Typography>
    <Typography>Null posterior: {result.null_posterior.name}</Typography>
    <Typography>Source spectrum: {result.source_spectrum.name}</Typography>
    <Typography variant="caption" sx={{ overflowWrap: 'anywhere' }}>Source spectrum ID: {result.source_spectrum.result_id}</Typography>
    {messages.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}

    <Typography variant="subtitle1">Observed fit comparison</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Observed assessment fits"><TableHead><TableRow>
      <TableCell>Model</TableCell><TableCell>Log likelihood</TableCell><TableCell>Free parameters</TableCell><TableCell>AIC</TableCell><TableCell>BIC</TableCell>
    </TableRow></TableHead><TableBody>{fitRows.map(({ label, value }) => <TableRow key={label}>
      <TableCell>{label}</TableCell><TableCell>{assessmentNumber(value.statistics.log_likelihood)}</TableCell>
      <TableCell>{value.statistics.n_free}</TableCell><TableCell>{assessmentNumber(value.statistics.aic)}</TableCell><TableCell>{assessmentNumber(value.statistics.bic)}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
    <Typography variant="body2">
      The likelihood-ratio statistic ({lrtLabel}) is {assessmentNumber(result.observed.lrt)}.
      It doubles the difference between the alternative and null log likelihoods from these refits.
      The calculation uses unrounded Gamma model ratios. AIC and BIC describe the same fitted bins.
      The Lorentzian amplitude has a boundary at zero, so this assessment uses the simulated reference distribution.
    </Typography>
    <Box role="img" aria-label="Compared PSD models"><PlotlyChart workspaceKey={`${PSD_ASSESSMENT_WORKSPACE_KEY}:modelPlot`} data={modelData} height={440}
      layout={{ showlegend: true, margin: { l: 64, r: 24, t: 24, b: 140 }, legend: { orientation: 'h', y: -0.25, yanchor: 'top' },
        xaxis: { title: { text: 'Frequency (Hz)', standoff: 14 }, type: 'log', automargin: true }, yaxis: { title: { text: `Power (${result.norm})` }, type: 'log' } }} /></Box>

    <Typography variant="subtitle1">Declared search domains</Typography>
    <Typography variant="body2">The highest-outlier check takes the maximum of {outlierScale} across all {result.display.original_bins.toLocaleString()} fitted bins, from {assessmentNumber(result.freq[0])} to {assessmentNumber(result.freq.at(-1))} Hz. The observed maximum is {assessmentNumber(result.observed.highest_outlier)} at {assessmentNumber(result.observed.highest_outlier_frequency)} Hz.</Typography>
    <Typography variant="body2">The likelihood-ratio test uses a Lorentzian centroid of {rangeText(centroid)} and FWHM of {rangeText(width)}. Fixed centroid or width values define a local template in those dimensions. Every trial repeats the captured deterministic-start procedure. This does not establish exhaustive or global optimization.</Typography>

    <Typography variant="subtitle1">{verified ? 'Posterior-predictive tail estimates' : 'Provisional recorded tail summaries'}</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Assessment tail estimates"><TableHead><TableRow>
      <TableCell>Statistic</TableCell><TableCell>Observed</TableCell><TableCell>Exceedances / requested trials</TableCell><TableCell>Tail estimate</TableCell><TableCell>95% Monte Carlo interval</TableCell><TableCell>Failed trial fits</TableCell>
    </TableRow></TableHead><TableBody>{tailRows.map(({ label, value }) => <TableRow key={label}>
      <TableCell>{label}</TableCell><TableCell>{assessmentNumber(value.observed)}</TableCell>
      <TableCell>{value.exceedances} / {value.total_trials}</TableCell><TableCell>{estimateText(value, verified)}</TableCell>
      <TableCell>{assessmentNumber(value.interval[0])} … {assessmentNumber(value.interval[1])}</TableCell><TableCell>{value.failed_trials}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
    {tailRows.some(({ value }) => value.exceedances === 0) ? <Alert severity="warning">Zero exceedances does not mean zero probability. Use the displayed finite upper bound and increase the simulation count when greater tail precision is needed.</Alert> : null}
    <Typography variant="body2">The reported intervals use Clopper–Pearson count bounds, with failed trials allowed to fall in either tail. They quantify simulation uncertainty conditional on the recorded empirical null posterior. Finite-chain and mixing uncertainty are separate. These posterior-predictive probabilities are not assumed to be uniform frequentist p-values or posterior probabilities that a QPO exists.</Typography>
    <Typography variant="body2">Simulation resolution is {assessmentNumber(result.tail.lrt.resolution)} per requested trial set. Histograms show only successful trial values from the bounded display projection; all requested trials contribute to the saved counts and conservative bounds.</Typography>

    <Box role="img" aria-label="Likelihood-ratio calibration"><PlotlyChart workspaceKey={`${PSD_ASSESSMENT_WORKSPACE_KEY}:lrtPlot`} data={lrtData} height={300}
      layout={{ showlegend: false, xaxis: { title: { text: lrtLabel }, range: lrtRange }, yaxis: { title: { text: 'Displayed successful trials' } },
        shapes: [{ type: 'line', x0: result.observed.lrt, x1: result.observed.lrt, y0: 0, y1: 1, yref: 'paper', line: { color: '#f59e0b', width: 2 } }],
        annotations: [{ x: result.observed.lrt, y: 1, yref: 'paper', text: 'Observed', showarrow: false, yshift: 12 }] }} /></Box>
    <Box role="img" aria-label="Highest-outlier calibration"><PlotlyChart workspaceKey={`${PSD_ASSESSMENT_WORKSPACE_KEY}:outlierPlot`} data={outlierData} height={300}
      layout={{ showlegend: false, xaxis: { title: { text: 'Maximum of 2m × power / continuum' }, range: outlierRange }, yaxis: { title: { text: 'Displayed successful trials' } },
        shapes: [{ type: 'line', x0: result.observed.highest_outlier, x1: result.observed.highest_outlier, y0: 0, y1: 1, yref: 'paper', line: { color: '#f59e0b', width: 2 } }],
        annotations: [{ x: result.observed.highest_outlier, y: 1, yref: 'paper', text: 'Observed', showarrow: false, yshift: 12 }] }} /></Box>
    <Typography variant="caption">Display projection: {result.freq.length.toLocaleString()} of {result.display.original_bins.toLocaleString()} frequency bins; {result.trials.index.length.toLocaleString()} of {result.display.original_trials.toLocaleString()} trials. Display subsets are not used to calculate tail counts or intervals.</Typography>
    {result.failures && result.failures.length > 0 ? <Accordion disableGutters elevation={0} sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography variant="body2">Recorded failed-trial preview ({result.failures.length} of {result.tail.lrt.failed_trials})</Typography></AccordionSummary>
      <AccordionDetails><Box sx={{ overflowX: 'auto', maxHeight: 320 }}><Table size="small" aria-label="Failed assessment trials"><TableHead><TableRow>
        <TableCell>Trial index</TableCell><TableCell>Stage</TableCell><TableCell>Reason</TableCell>
      </TableRow></TableHead><TableBody>{result.failures.map((failure) => <TableRow key={failure.index}>
        <TableCell>{failure.index}</TableCell><TableCell>{failure.stage}</TableCell><TableCell>{failure.message}</TableCell>
      </TableRow>)}</TableBody></Table></Box></AccordionDetails>
    </Accordion> : null}
    {result.limitations.map((message) => <Typography key={message} variant="body2" color="text.secondary">{message}</Typography>)}
    <Alert severity="info">Calibration assumes independent Gamma-distributed powers at the original bin centers. Observation-window effects and bin integration are not calibrated by this procedure.</Alert>
    <Accordion disableGutters elevation={0} sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography variant="body2">Recorded simulation protocol</Typography></AccordionSummary>
      <AccordionDetails><Typography component="pre" variant="caption" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(result.protocol, null, 2)}</Typography></AccordionDetails>
    </Accordion>
    <Typography variant="body2">{result.display.export_full_trials_available
      ? 'Use Utilities → I/O Functionality → Export / conversion to export the matching stored assessment by identity. The full table preserves every trial, its success flag, fitted statistics and simulation settings.'
      : 'This historical view preserves recorded summaries and previews. It does not contain the complete trial record needed for scientific export.'}</Typography>
  </Stack></CardContent></Card>;
}
