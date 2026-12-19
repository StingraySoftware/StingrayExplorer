import { extraLabel } from './psdComponents';
import { useMemo } from 'react';
import {
  Alert, Box, Card, CardContent, Chip, FormControl, InputLabel, MenuItem, Select,
  Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import type { Data } from 'plotly.js';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import PlotlyChart from '@/components/plots/PlotlyChart';
import type { PSDPosteriorView, PosteriorPrior } from '@/api/posteriorApi';
import { PSD_POSTERIOR_WORKSPACE_KEY } from '@/api/posteriorSession';
import { useWorkspaceState } from '@/api/workspaceSession';
import type { AnalysisResultIdentity as ResultIdentity, AnalysisResultStatus } from '@/hooks/useAnalysisRunner';

const LABELS: Record<string, string> = {
  noise: 'Noise level',
  continuum_amplitude: 'Continuum amplitude',
  continuum_index: 'Continuum index',
  lorentzian_amplitude: 'Lorentzian peak height',
  lorentzian_frequency: 'Lorentzian centroid (Hz)',
  lorentzian_fwhm: 'Lorentzian FWHM (Hz)',
};
export const posteriorParameterLabel = (name: string) => LABELS[name] ?? extraLabel(name);
export const posteriorNumber = (value: number | null | undefined): string =>
  typeof value === 'number' && Number.isFinite(value) ? value.toPrecision(6) : 'Unavailable';

function priorDescription(prior?: PosteriorPrior) {
  if (!prior) return 'Unavailable';
  if ('location' in prior) {
    const family = prior.kind === 'truncated_normal' ? 'Truncated normal' : 'Truncated Cauchy';
    return family + ' · location ' + posteriorNumber(prior.location) + ' · scale ' + posteriorNumber(prior.scale);
  }
  return prior.kind === 'log_uniform' ? 'Log-uniform' : 'Uniform';
}

interface Props {
  result: PSDPosteriorView;
  inputs: Readonly<Record<string, unknown>> | null;
  currentInputs: Record<string, unknown>;
  identity: ResultIdentity | null;
  status: AnalysisResultStatus;
  warnings: string[];
  latestRequestCancelled: boolean;
}

/** Render bounded samples while retaining full-chain summaries as authoritative. */
export default function PSDPosteriorResults({ result, inputs, currentInputs, identity, status, warnings, latestRequestCancelled }: Props) {
  const [selectedParameter, setSelectedParameter] = useWorkspaceState(`${PSD_POSTERIOR_WORKSPACE_KEY}:displayParameter`, '');
  const parameter = result.parameter_order.includes(selectedParameter) ? selectedParameter : result.parameter_order[0];
  const parameterIndex = result.parameter_order.indexOf(parameter);
  const diagnosticsVerified = result.display.full_chain_diagnostics_verified === true;
  const reliable = diagnosticsVerified && result.diagnostics.status === 'adequate' && result.diagnostics.reliable;
  const summaries = new Map(result.summaries.map((item) => [item.name, item]));
  const messages = [...new Set([
    ...result.warnings, ...warnings, ...result.diagnostics.warnings,
  ])];
  const predictiveTraces = useMemo<Data[]>(() => {
    const { mean_model_quantiles: model, observed_power_quantiles: observed, levels } = result.predictive;
    const medianIndex = Math.max(0, levels.indexOf(0.5));
    const last = levels.length - 1;
    return [
      { x: result.freq, y: observed[0], type: 'scatter', mode: 'lines', name: 'Observed-power predictive lower', line: { width: 0 }, showlegend: false },
      { x: result.freq, y: observed[last], type: 'scatter', mode: 'lines', name: 'Observed-power predictive interval', line: { width: 0 }, fill: 'tonexty', fillcolor: 'rgba(99, 102, 241, 0.17)' },
      { x: result.freq, y: model[0], type: 'scatter', mode: 'lines', name: 'Mean-model lower', line: { width: 0 }, showlegend: false },
      { x: result.freq, y: model[last], type: 'scatter', mode: 'lines', name: 'Mean-model uncertainty interval', line: { width: 0 }, fill: 'tonexty', fillcolor: 'rgba(0, 212, 170, 0.3)' },
      { x: result.freq, y: model[medianIndex], type: 'scatter', mode: 'lines', name: 'Posterior median mean model', line: { width: 2, color: '#00d4aa' } },
      { x: result.freq, y: result.power, type: 'scattergl', mode: 'markers', name: 'Observed powers', marker: { size: 3, color: '#cbd5e1' } },
    ];
  }, [result]);
  const traceData = useMemo<Data[]>(() => result.traces.walker_indices.map((walker, index) => ({
    x: result.traces.steps,
    y: result.traces.values.map((step) => step[index]?.[parameterIndex] ?? null),
    type: 'scattergl', mode: 'lines', name: `Walker ${walker}`, line: { width: 1 },
  })), [result, parameterIndex]);
  const marginalData = useMemo<Data[]>(() => [{
    x: result.posterior_samples.map((draw) => draw[parameterIndex]),
    type: 'histogram', histnorm: 'probability density', name: 'Retained sample preview',
    nbinsx: 40, marker: { color: '#00d4aa' },
  }], [result, parameterIndex]);
  const correlationData = useMemo<Data[]>(() => result.correlation ? [{
    z: result.correlation, x: result.parameter_order.map(posteriorParameterLabel),
    y: result.parameter_order.map(posteriorParameterLabel), type: 'heatmap',
    zmin: -1, zmax: 1, colorscale: 'RdBu', reversescale: true,
    colorbar: { title: { text: 'Correlation' } },
  }] : [], [result]);
  const acceptance = result.diagnostics.acceptance_fraction;
  const acceptanceMean = acceptance.reduce((sum, value) => sum + value, 0) / acceptance.length;

  return <Card variant="outlined" component="section" role="region" aria-label="PSD posterior result"><CardContent><Stack spacing={2}>
    <Typography variant="h6">Recorded posterior: {result.name}</Typography>
    <AnalysisResultIdentity
      exportType={result.display.export_full_chain_available ? 'analysis_result' : undefined}
      inputs={inputs} currentInputs={currentInputs} identity={identity} status={status}
      result={result} latestRequestCancelled={latestRequestCancelled} />
    {status === 'stale' ? <Alert severity="info">Read-only posterior snapshot. Recorded summaries and display previews are preserved without sampling again.</Alert> : null}
    {!result.display.export_full_chain_available ? <Alert severity="warning">Only a display snapshot is available. Full-chain export requires the matching stored posterior product. Open a project containing that full product to export its samples.</Alert> : null}
    {!diagnosticsVerified ? <Alert severity="warning">Historical preview: full-chain diagnostics are unavailable or unverified. Recorded diagnostics are displayed for reference; quantiles and predictive plots are provisional.</Alert> : null}
    <Typography>Parent fit: {result.parent_fit.name}</Typography>
    <Typography sx={{ overflowWrap: 'anywhere' }}>Parent fit ID: {result.parent_fit.result_id}</Typography>
    <Typography>Source spectrum: {result.source_spectrum.name}</Typography>
    <Typography sx={{ overflowWrap: 'anywhere' }}>Source spectrum ID: {result.source_spectrum.result_id}</Typography>
    {result.grouping ? <Alert severity="warning">Grouped-bin posterior with {result.m} temporal averages. The predictive Gamma shape for each bin uses its original Fourier count. Check the original spectrum when the modeled mean varies substantially within a group.</Alert> : null}
    <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}>
      <Chip variant="outlined" color={reliable ? 'success' : 'warning'} sx={{ borderColor: reliable ? 'success.main' : 'warning.main' }} label={reliable ? 'Adequate sampling diagnostics' : 'Qualified sampling result'} />
      <Chip label={`${result.display.original_draws.toLocaleString()} retained draws`} />
      <Chip label={`${result.display.original_walkers} walkers`} />
    </Stack>
    <Alert severity={reliable ? 'info' : 'warning'}>
      {!diagnosticsVerified
        ? 'The complete chain is required to verify sampling diagnostics. This display preview cannot establish the reliability of its recorded summaries.'
        : reliable
        ? 'Autocorrelation-based sampling checks passed their declared heuristics. Posterior quantiles remain conditional on the selected priors and PSD model.'
        : 'Sampling is insufficient for reliable posterior summaries. Quantiles and predictive plots below are provisional and require a longer or better-mixing run.'}
    </Alert>
    {messages.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
    <Typography variant="body2">Warmup is discarded. The recorded chain contains {result.display.original_steps.toLocaleString()} retained steps per walker. Mean acceptance fraction: {posteriorNumber(acceptanceMean)}; acceptance alone does not establish mixing.</Typography>
    <Typography variant="subtitle1">Recorded priors and fixed parameters</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Recorded posterior priors"><TableHead><TableRow>
      <TableCell>Parameter</TableCell><TableCell>Prior or fixed value</TableCell><TableCell>Bounds</TableCell>
    </TableRow></TableHead><TableBody>{result.parameters.map((item) => <TableRow key={item.name}>
      <TableCell>{posteriorParameterLabel(item.name)}</TableCell>
      <TableCell>{item.fixed ? `Fixed at ${posteriorNumber(item.value)}` : priorDescription(result.priors[item.name])}</TableCell>
      <TableCell>{item.fixed ? 'Fixed' : `${posteriorNumber(result.priors[item.name]?.lower)} … ${posteriorNumber(result.priors[item.name]?.upper)}`}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
    <Typography variant="subtitle1">{reliable ? 'Conditional posterior quantiles' : 'Provisional sample quantiles'}</Typography>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Posterior parameter summaries"><TableHead><TableRow>
      <TableCell>Parameter</TableCell><TableCell>Median</TableCell><TableCell>Central 68%</TableCell><TableCell>Central 95%</TableCell><TableCell>Mean Monte Carlo error</TableCell>
    </TableRow></TableHead><TableBody>{result.parameters.map((item) => {
      const row = summaries.get(item.name);
      return <TableRow key={item.name}><TableCell>{posteriorParameterLabel(item.name)}</TableCell>
        <TableCell>{item.fixed ? posteriorNumber(item.value) : posteriorNumber(row?.q50)}</TableCell>
        <TableCell>{item.fixed ? 'Fixed' : `${posteriorNumber(row?.q16)} … ${posteriorNumber(row?.q84)}`}</TableCell>
        <TableCell>{item.fixed ? 'Fixed' : `${posteriorNumber(row?.q025)} … ${posteriorNumber(row?.q975)}`}</TableCell>
        <TableCell>{item.fixed ? 'Fixed' : posteriorNumber(row?.mcse_mean)}</TableCell></TableRow>;
    })}</TableBody></Table></Box>
    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Sampling diagnostics"><TableHead><TableRow>
      <TableCell>Parameter</TableCell><TableCell>Autocorrelation time</TableCell><TableCell>Effective sample size</TableCell><TableCell>Steps / autocorrelation time</TableCell><TableCell>Prior-boundary fraction</TableCell>
    </TableRow></TableHead><TableBody>{result.diagnostics.per_parameter.map((item) => <TableRow key={item.name}>
      <TableCell>{posteriorParameterLabel(item.name)}</TableCell><TableCell>{posteriorNumber(item.autocorrelation_time)}</TableCell>
      <TableCell>{posteriorNumber(item.effective_sample_size)}</TableCell><TableCell>{posteriorNumber(item.steps_per_tau)}</TableCell><TableCell>{posteriorNumber(item.boundary_fraction)}</TableCell>
    </TableRow>)}</TableBody></Table></Box>
    {result.diagnostics.limitations.map((message) => <Typography key={message} variant="body2" color="text.secondary">{message}</Typography>)}
    <Typography variant="body2">One interacting ensemble is used. These diagnostics cannot establish exploration of every posterior mode; R-hat is not computed from ensemble walkers.</Typography>
    <Box role="img" aria-label="Posterior predictive spectrum"><PlotlyChart workspaceKey={`${PSD_POSTERIOR_WORKSPACE_KEY}:predictivePlot`} data={predictiveTraces} height={500}
      layout={{
        showlegend: true,
        margin: { l: 64, r: 24, t: 24, b: 156 },
        legend: { orientation: 'h', x: 0, xanchor: 'left', y: -0.25, yanchor: 'top' },
        xaxis: { title: { text: 'Frequency (Hz)', standoff: 14 }, type: 'log', automargin: true },
        yaxis: { title: { text: `Power (${result.norm})` }, type: 'log' },
      }} /></Box>
    <Typography variant="body2">Mean-model bands describe parameter uncertainty; observed-power predictive bands also include Gamma measurement scatter. Bounds shown are quantiles {result.predictive.levels[0]}–{result.predictive.levels.at(-1)} from {result.predictive.draws} predictive draws. The original bin-center model has no observation-window convolution or bin integration. No QPO detection significance is inferred.</Typography>
    <Typography variant="caption">Display projection: {result.freq.length.toLocaleString()} of {result.display.original_bins.toLocaleString()} frequency bins; {result.posterior_samples.length.toLocaleString()} of {result.display.original_draws.toLocaleString()} draws; {result.traces.steps.length} steps and {result.traces.walker_indices.length} walkers in traces. Recorded summaries were computed from the complete retained chain.</Typography>
    <FormControl size="small" sx={{ maxWidth: 360 }}><InputLabel id="posterior-display-parameter-label">Display parameter</InputLabel>
      <Select labelId="posterior-display-parameter-label" label="Display parameter" value={parameter ?? ''} onChange={(event) => setSelectedParameter(event.target.value)}>
        {result.parameter_order.map((name) => <MenuItem key={name} value={name}>{posteriorParameterLabel(name)}</MenuItem>)}
      </Select>
    </FormControl>
    <Box role="img" aria-label="Posterior traces"><PlotlyChart workspaceKey={`${PSD_POSTERIOR_WORKSPACE_KEY}:tracePlot`} data={traceData} height={260}
      layout={{ showlegend: false, xaxis: { title: { text: 'Retained step (display subset)' } }, yaxis: { title: { text: posteriorParameterLabel(parameter ?? '') } } }} /></Box>
    <Box role="img" aria-label="Posterior marginals"><PlotlyChart workspaceKey={`${PSD_POSTERIOR_WORKSPACE_KEY}:marginalPlot`} data={marginalData} height={260}
      layout={{ showlegend: false, xaxis: { title: { text: posteriorParameterLabel(parameter ?? '') } }, yaxis: { title: { text: 'Preview density' } } }} /></Box>
    {result.correlation ? <Box role="img" aria-label="Posterior correlation"><PlotlyChart workspaceKey={`${PSD_POSTERIOR_WORKSPACE_KEY}:correlationPlot`} data={correlationData} height={320}
      layout={{ xaxis: { automargin: true }, yaxis: { automargin: true } }} /></Box> : <Alert severity="warning">Posterior correlation is unavailable for this retained chain.</Alert>}
    <Typography variant="body2">{result.display.export_full_chain_available
      ? 'Full-chain export and project preservation require the matching stored posterior product. Use Utilities → I/O Functionality → Export / conversion to select that product by identity. This display view contains recorded summaries and previews.'
      : 'This view preserves recorded summaries and previews. It does not contain the full posterior chain.'}</Typography>
  </Stack></CardContent></Card>;
}
